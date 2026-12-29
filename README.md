# kallisti-deluge-watch
Python bot to scan Kallisti channel for magnet links and add them via local deluge-console.

Meant for personal use: Only supports one user to listen to. Only adds to a locally-running instance of `deluged`.

## Usage
1. Make an account for the bot on the Kallisti server.
2. Make a channel for the bot and join it, or join an existing one.
3. Log in as the bot and grant a new access token under Settings → Account → Access tokens, checking "May post" in order to allow it to respond to commands.
4. Edit `bot.env` with the server address, token you just made, the channel name, the user to listen to, the download directory prefix, and deluge's daemon port.
5. Run `chmod 600 bot.env`
6. Launch with `python3 bot.py` or use screen/tmux to keep it running while not in terminal.

## Tested on:
```
deluged 2.2.0
python3 3.14.0
```
