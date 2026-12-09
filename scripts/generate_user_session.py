"""Link the reader Telegram account with a QR code and print TELEGRAM_USER_SESSION_STRING.

Telegram no longer delivers in-app login codes to third-party clients, so the old
phone/code flow of this script stopped working. QR ("Link Desktop Device") login still
works, and it is the flow used here:

1. The script prints a QR code in the terminal (and writes it to a PNG file next to
   the session file).
2. You scan it with the reader account's Telegram app:
   Settings -> Devices -> Link Desktop Device.
3. The script prints TELEGRAM_USER_SESSION_STRING for your .env / deploy secrets.

Run it on your own PC; the deployed container only needs the printed string. The
session file and the PNG are created in the folder you run the script from.

Usage:
    python scripts/generate_user_session.py
    python scripts/generate_user_session.py --fresh   # delete the local session file and link again
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import getpass
import os
import sqlite3
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path
from typing import Optional, Tuple

from pyrogram import Client, raw
from pyrogram.errors import FloodWait, RPCError, SessionPasswordNeeded
from pyrogram.handlers import RawUpdateHandler
from pyrogram.session import Auth, Session

DEFAULT_SESSION_NAME = "session_maker"
QR_PNG_NAME = "session_login_qr.png"
QR_PNG_SCALE = 8


def log(message: str) -> None:
    print(message, flush=True)


def configure_console() -> None:
    """Keep the QR blocks printable when stdout is piped or uses a legacy code page."""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # pragma: no cover - best effort only
        pass


def login_url(token: bytes) -> str:
    """Return the ``tg://login`` URL that Telegram apps accept for this login token."""
    return "tg://login?token=" + base64.urlsafe_b64encode(token).rstrip(b"=").decode()


def build_qr(url: str):
    import qrcode

    qr = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_L)
    qr.add_data(url)
    qr.make(fit=True)
    return qr


def png_bytes(qr, scale: int = QR_PNG_SCALE) -> bytes:
    """Encode a QR matrix as a grayscale PNG with the standard library only."""
    matrix = qr.get_matrix()
    side = len(matrix) * scale
    pixels = bytearray()
    for row in matrix:
        line = bytearray(b"\x00")  # PNG per-row filter type: none
        for module in row:
            line += bytes((0 if module else 255,)) * scale
        pixels += line * scale

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    ihdr = struct.pack(">IIBBBBB", side, side, 8, 0, 0, 0, 0)  # 8 bit grayscale
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(pixels), 9))
        + chunk(b"IEND", b"")
    )


def open_file(path: Path) -> None:
    """Open a file with the OS default viewer, ignoring failures."""
    try:
        if hasattr(os, "startfile"):  # Windows
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception as exc:  # pragma: no cover - best effort only
        log(f"(Could not open {path} automatically: {exc})")


def show_qr(url: str, png_path: Path, open_viewer: bool) -> None:
    qr = None
    try:
        qr = build_qr(url)
    except ImportError:
        log("Install the 'qrcode' package to see the QR code: python -m pip install qrcode")

    if qr is not None:
        log("")
        try:
            qr.print_ascii(invert=True)
        except Exception as exc:
            log(f"(This terminal cannot render the QR code: {exc}; use {png_path} instead)")
        try:
            png_path.write_bytes(png_bytes(qr))
            log(f"QR image written to {png_path}")
            if open_viewer:
                open_file(png_path)
        except OSError as exc:
            log(f"Could not write {png_path}: {exc}")

    log("")
    log("Scan the QR code with the reader account's Telegram app:")
    log("    Telegram -> Settings -> Devices -> Link Desktop Device")
    log(f"Or open this link on the device where that account is logged in:\n    {url}")
    log("")


async def switch_dc(app: Client, dc_id: int) -> None:
    """Move the (not yet authorized) client to another DC with a fresh auth key.

    Telegram answers 1st-time QR requests with the account's home DC, so the client has
    to reconnect there before the login token can be imported.
    """
    log(f"Account lives on Telegram DC {dc_id}, reconnecting there ...")
    await app.session.stop()
    test_mode = await app.storage.test_mode()
    auth_key = await Auth(app, dc_id, test_mode).create()
    await app.storage.dc_id(dc_id)
    await app.storage.auth_key(auth_key)
    app.session = Session(app, dc_id, auth_key, test_mode)
    await app.session.start()


async def sign_in_with_qr(app: Client, api_id: int, api_hash: str) -> "raw.base.User":
    """Run the QR login loop and return the linked user."""
    scanned = asyncio.Event()

    async def on_raw_update(_client: Client, update, users, chats) -> None:
        # Telegram notifies the client once a device scanned and confirmed the QR code.
        if isinstance(update, raw.types.UpdateLoginToken):
            scanned.set()

    app.add_handler(RawUpdateHandler(on_raw_update))
    # `connect()` alone does not feed updates to handlers, so start the dispatcher here.
    await app.dispatcher.start()

    export_token = raw.functions.auth.ExportLoginToken(api_id=api_id, api_hash=api_hash, except_ids=[])
    first_qr = True
    failures = 0

    try:
        while True:
            try:
                result = await app.invoke(export_token)
            except FloodWait as exc:
                log(f"Telegram asked to wait {exc.value}s before requesting a QR code again ...")
                await asyncio.sleep(exc.value + 1)
                continue
            except RPCError as exc:
                failures += 1
                if failures > 5:
                    raise
                log(f"Could not get a login token ({exc}), retrying ...")
                await asyncio.sleep(2)
                continue

            if isinstance(result, raw.types.auth.LoginTokenMigrateTo):
                await switch_dc(app, result.dc_id)
                result = await app.invoke(raw.functions.auth.ImportLoginToken(token=result.token))

            if isinstance(result, raw.types.auth.LoginTokenSuccess):
                return result.authorization.user

            url = login_url(result.token)
            seconds_left = max(int(result.expires - time.time()), 1)
            log(f"QR code valid for ~{seconds_left}s. Waiting for you to scan it ...")
            show_qr(url, Path(QR_PNG_NAME), open_viewer=first_qr)
            first_qr = False

            scanned.clear()
            try:
                await asyncio.wait_for(scanned.wait(), timeout=max(seconds_left - 2, 1))
            except asyncio.TimeoutError:
                log("QR code expired before it was scanned, generating a new one ...\n")
            else:
                log("Scan received, checking the login ...")
    finally:
        await app.dispatcher.stop()


async def resolve_two_step_password(app: Client) -> None:
    """Ask for the 2FA password when the linked session still needs it."""
    try:
        await app.invoke(raw.functions.updates.GetState())
    except SessionPasswordNeeded:
        pass
    else:
        return

    log("This account has two-step verification; Telegram needs the password to finish the login.")
    for _ in range(3):
        password = getpass.getpass("Two-step verification password: ")
        try:
            await app.check_password(password)
        except RPCError as exc:
            log(f"Password rejected: {exc}")
        else:
            return
    raise SystemExit("Too many failed 2FA attempts.")


def user_label(user) -> str:
    name = " ".join(part for part in (getattr(user, "first_name", None), getattr(user, "last_name", None)) if part)
    username = getattr(user, "username", None)
    user_id = getattr(user, "id", "?")
    return f"{name or 'unknown'} (id={user_id}{', @' + username if username else ''})"


async def connect_client(app: Client, timeout: float = 60.0) -> None:
    """Connect, with a bounded wait so a bad API id or a dead network cannot hang forever."""
    try:
        await asyncio.wait_for(app.connect(), timeout=timeout)
    except asyncio.TimeoutError:
        raise SystemExit(
            f"Could not reach Telegram within {int(timeout)}s. Check your internet connection and "
            "that TELEGRAM_API_ID / TELEGRAM_API_HASH are correct."
        )


async def close_client(app: Client) -> None:
    """Disconnect a client that was only `connect()`ed (its dispatcher is stopped already)."""
    if app.is_connected:
        await app.disconnect()


def session_client(name: str, api_id: int, api_hash: str) -> Client:
    """Build a client whose session file lives in the directory you run this script from."""
    return Client(name, api_id=api_id, api_hash=api_hash, workdir=str(Path.cwd()))


async def link_with_qr(name: str, api_id: int, api_hash: str) -> str:
    """Perform a fresh QR login and return the exported session string."""
    app = session_client(name, api_id, api_hash)
    await connect_client(app)
    try:
        log("Requesting a login QR code ...")
        user = await sign_in_with_qr(app, api_id, api_hash)
        await app.storage.user_id(user.id)
        await app.storage.is_bot(False)
        log(f"Linked as {user_label(user)}")
        await resolve_two_step_password(app)
        return await app.export_session_string()
    finally:
        await close_client(app)


async def reuse_stored_session(name: str, api_id: int, api_hash: str) -> Optional[str]:
    """Export the session string of a session file that is already on disk.

    Returns ``None`` when that file cannot be used and a new QR login is needed.
    """
    app = session_client(name, api_id, api_hash)
    await connect_client(app)
    try:
        if not await app.storage.user_id():
            log("Session file is not logged in yet; starting a QR login.")
            return None

        try:
            await app.invoke(raw.functions.updates.GetState())
        except SessionPasswordNeeded:
            await resolve_two_step_password(app)
        except RPCError as exc:
            log(f"Stored session no longer works ({exc}); starting a new QR login.")
            return None

        log("Reusing the session file that is already in this folder.")
        return await app.export_session_string()
    finally:
        await close_client(app)


async def verify_session_string(session_string: str, api_id: int, api_hash: str):
    """Connect with the exported string to prove that it really works."""
    app = Client(
        "session_verify",
        api_id=api_id,
        api_hash=api_hash,
        session_string=session_string,  # implies in_memory=True, nothing is written to disk
        no_updates=True,
    )
    async with app:
        return await app.get_me()


def remove_session_files(name: str) -> None:
    for suffix in (".session", ".session-journal"):
        path = Path(name + suffix)
        if path.exists():
            path.unlink()
            log(f"Removed {path}")


def read_api_credentials() -> Tuple[int, str]:
    api_id = os.getenv("TELEGRAM_API_ID", "").strip() or input("TELEGRAM_API_ID: ").strip()
    api_hash = os.getenv("TELEGRAM_API_HASH", "").strip() or input("TELEGRAM_API_HASH: ").strip()
    if not api_id or not api_hash:
        raise SystemExit("TELEGRAM_API_ID and TELEGRAM_API_HASH are required.")
    return int(api_id), api_hash


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Link the reader account by QR and export its session string.")
    parser.add_argument(
        "--name",
        default=DEFAULT_SESSION_NAME,
        help=f"local session file name (default: {DEFAULT_SESSION_NAME})",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="delete the existing local session file and link again instead of reusing it",
    )
    return parser.parse_args()


async def main() -> None:
    configure_console()
    args = parse_args()
    api_id, api_hash = read_api_credentials()

    session_string = None
    if not args.fresh:
        try:
            session_string = await reuse_stored_session(args.name, api_id, api_hash)
        except SystemExit:
            raise
        except (sqlite3.Error, ValueError) as exc:
            raise SystemExit(
                f"Could not read the existing '{args.name}.session' file: {exc}\n"
                f"Delete it (or rerun with --fresh) and try again."
            )
    if session_string is None:
        remove_session_files(args.name)
        session_string = await link_with_qr(args.name, api_id, api_hash)

    log("\nVerifying the session string ...")
    try:
        me = await verify_session_string(session_string, api_id, api_hash)
    except Exception as exc:
        log(f"Could not verify the session string: {exc}")
        log("The string is printed below, but test it before deploying.")
    else:
        log(f"Session string works for {user_label(me)}")

    log("\n" + "=" * 72)
    log("Add this to your .env (or to your deploy secrets):\n")
    log(f"TELEGRAM_USER_SESSION_STRING={session_string}")
    log("=" * 72)
    log("\nKeep it secret: it grants full access to the reader account.")
    log(f"'{args.name}.session' and '{QR_PNG_NAME}' in this folder can be deleted afterwards.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        raise SystemExit("Aborted.")
    except RPCError as exc:
        raise SystemExit(
            f"Telegram refused the login: {exc}\n"
            "Check that TELEGRAM_API_ID / TELEGRAM_API_HASH belong to the same my.telegram.org app."
        )
