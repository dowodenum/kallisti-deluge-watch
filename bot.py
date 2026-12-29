#!/usr/bin/env python3
"""Watch a private Kallisti text channel and add posted magnets to deluged.

Message format:   magnet:?xt=urn:btih:...  directory
The directory is always appended to BASE_DIR and must not contain spaces.
With no directory, the download goes to BASE_DIR itself.

Needs only Python 3 and deluge-console.
Settings are read from bot.env, next to this script.
"""
import json
import logging
import base64
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


def load_env(path):
    """Read KEY=value lines; variables already set in the shell take priority."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_env(Path(__file__).resolve().with_name("bot.env"))


def env(name, default=None):
    value = os.environ.get(name, default)
    if not value:
        sys.exit(f"set {name}")
    return value


URL = env("KALLISTI_URL").rstrip("/")
TOKEN = env("KALLISTI_TOKEN")
CHANNEL = env("KALLISTI_CHANNEL").lstrip("#")
OWNER = env("KALLISTI_OWNER")            # your account name
DELUGE_PORT = int(env("DELUGE_PORT", "58846"))
BASE_DIR = os.path.realpath(os.path.expanduser(env("BASE_DIR", "/home/user/Downloads/")))
STATE = Path(os.path.expanduser(env("STATE_FILE", "~/.kallisti-deluge-bot.state")))

log = logging.getLogger("bot")


def request(path, body=None, timeout=30):
    req = urllib.request.Request(
        URL + "/api/agent/" + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": "Bearer " + TOKEN,
            "Content-Type": "application/json",
            "User-Agent": "kallisti-deluge-bot/1.0",
        },
    )
    return urllib.request.urlopen(req, timeout=timeout)


def get_json(path):
    with request(path) as resp:
        return json.load(resp)


def reply(channel, message_id, text=None, emoji=None):
    """Best effort: a failed reply must not cause a torrent to be re-added."""
    try:
        if emoji:
            path = f"channels/{channel}/messages/{message_id}/reactions"
            request(path, {"emoji": emoji}).close()
        if text:
            body = {"text": text, "reply": message_id, "nonce": f"dl-{message_id}"}
            request(f"channels/{channel}/messages", body).close()
    except OSError as e:
        log.warning("could not reply: %s", e)


def parse(text):
    """Return (magnet, directory), or None if this is not a download request."""
    parts = text.strip().split(None, 1)
    if not parts:
        return None
    magnet = parts[0].strip("<>")
    if not magnet.lower().startswith("magnet:?"):
        return None
    directory = parts[1].strip() if len(parts) > 1 else ""
    return magnet, directory


DUPLICATE = "Not added: that torrent is already in Deluge"


def console(command):
    return subprocess.run(
        ["deluge-console", f"connect 127.0.0.1:{DELUGE_PORT}; {command}"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        universal_newlines=True, errors="replace", timeout=60,
    ).stdout


def info_hash(magnet):
    """The torrent's hex hash, or None if the magnet doesn't have a usable one."""
    match = re.search(r"xt=urn:btih:([0-9a-fA-F]{40}|[a-zA-Z2-7]{32})(?:&|$)", magnet)
    if not match:
        return None
    value = match.group(1)
    return value.lower() if len(value) == 40 else base64.b32decode(value.upper()).hex()


def add_torrent(magnet, path):
    """Add via deluge-console. None on success, else why it was refused.

    Raises if the outcome is unclear (e.g. deluged is down), so we retry.
    """
    # Look first: Deluge 1.3 can report success for a torrent it already has.
    wanted = info_hash(magnet)
    if wanted and re.search(rf"^ID: {wanted}\b", console(f"info -v {wanted}"), re.M):
        return DUPLICATE
    # The console splits commands on ";" and words like a shell does.
    for char in ";'\"\\":
        magnet = magnet.replace(char, f"%{ord(char):02X}")
    output = console(f"add -p '{path}' '{magnet}'")
    lines = output.splitlines()
    if any(line.startswith("Torrent added") for line in lines):
        return None
    for line in lines:
        if line.startswith("Torrent was not added"):
            if "already" in line.lower():
                return DUPLICATE
            return "Not added: " + line.split("'>: ", 1)[-1].replace("Torrent was not added: ", "")[:300]
    raise RuntimeError("deluge-console: " + output.strip()[-500:])


def resolve(directory):
    if any(c.isspace() for c in directory):
        raise ValueError("directory must not contain spaces (and send one magnet per message)")
    # lstrip: "/tv" means BASE_DIR/tv, not /tv
    if any(c in directory for c in ";'\"\\"):
        raise ValueError("directory must not contain quotes, semicolons or backslashes")
    path = os.path.realpath(os.path.join(BASE_DIR, directory.lstrip("/")))
    if os.path.commonpath([BASE_DIR, path]) != BASE_DIR:
        raise ValueError(f"directory must be inside {BASE_DIR}")
    return path


def handle(msg):
    # Admins and moderators can see private channels, so check the author too.
    if msg.get("webhook") or not msg.get("verified") or msg.get("author") != OWNER:
        return
    parsed = parse(msg.get("text", ""))
    if parsed is None:
        return
    channel, message_id = msg["channel"], msg["id"]
    try:
        path = resolve(parsed[1])
    except ValueError as e:
        reply(channel, message_id, f"Not added: {e}")
        return

    if "xt=urn:bt" not in parsed[0]:
        reply(channel, message_id, "Not added: that magnet link has no torrent hash")
        return
    # If deluged is down this raises, and the message is retried later.
    error = add_torrent(parsed[0], path)
    if error:
        log.error(error)
        reply(channel, message_id, error)
        return
    log.info("added message %s to %s", message_id, path)
    reply(channel, message_id, emoji="✅")


def process(msg):
    """Handle a message once, remembering how far we have got."""
    if msg["id"] <= int(STATE.read_text()):
        return
    handle(msg)
    STATE.write_text(str(msg["id"]))


def find_channel():
    for ch in get_json("channels")["channels"]:
        if ch["name"].lstrip("#") == CHANNEL:
            return ch["id"]
    raise RuntimeError(f"#{CHANNEL} not found: is the bot a member?")


def catch_up(channel):
    """Process anything posted while we were disconnected."""
    if not STATE.exists():
        # First run: start from now, don't replay the channel's history.
        newest = get_json(f"channels/{channel}/messages?limit=1")["messages"]
        STATE.write_text(str(newest[-1]["id"] if newest else 0))
        return
    last = int(STATE.read_text())
    missed, before = [], ""
    while True:
        page = get_json(f"channels/{channel}/messages?limit=100{before}")
        msgs = page["messages"]
        missed += [m for m in msgs if m["id"] > last]
        if not msgs or not page["more"] or msgs[0]["id"] <= last:
            break
        before = f"&before={msgs[0]['id']}"
    for msg in sorted(missed, key=lambda m: m["id"]):
        process(msg)


def listen():
    channel = find_channel()
    # Open the stream before catching up, so nothing falls in between.
    # The server pings every 25s, so 90s of silence means a dead link.
    with request("events", timeout=90) as stream:
        catch_up(channel)
        log.info("listening on #%s", CHANNEL)
        event = None
        for raw in stream:
            line = raw.decode().rstrip("\r\n")
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:") and event == "message":
                msg = json.loads(line[5:])["message"]
                if msg["channel"] == channel:
                    process(msg)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if not URL.startswith("https://"):
        sys.exit("KALLISTI_URL must be https://, or the token travels in the clear")
    delay = 5
    while True:
        started = time.monotonic()
        try:
            listen()
            log.warning("stream closed")
        except Exception as e:
            log.warning("%s: %s", type(e).__name__, e)
        if time.monotonic() - started > 60:
            delay = 5
        time.sleep(delay)
        delay = min(delay * 2, 300)


if __name__ == "__main__":
    main()
