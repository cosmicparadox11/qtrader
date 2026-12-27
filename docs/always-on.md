# Moving the desk to a machine that is always on

A PC that sleeps cannot guard a stop. Upstox also lets a program read an account, or send orders, only from a fixed internet address that you registered. So the practice run of Phase 8 needs a small rented computer (a VPS), or a PC at home that never sleeps and has a fixed address from your internet provider.

None of this has been tried yet. The steps are for Ubuntu Linux with 4 GB of memory or more.

1. Rent the machine with a fixed IPv4 address. Turn on its firewall for everything except SSH. The dashboard and the database accept connections from that machine only, and should stay that way.
2. Make a normal user called `desk`, not root, and install uv and Claude Code for it, as in the README.
3. Copy this folder there, without `.venv`. To move your books too, stop the watch first and take `.data` along. Its database files work only on the same kind of system, so from Windows to Linux start with new books.
4. Put your keys into `.env` on that machine yourself, and run `chmod 600 .env`.
5. Run `uv sync` and `uv run python -m qtrader setup`.
6. Register the address on Upstox's Developer Apps page. It can be changed once a week. See [their notes](https://upstox.com/developer/api-documentation/announcements/algo-trading-circular/).
7. Let the watch start by itself. Save this as `/etc/systemd/system/qtrader.service`:

```
[Unit]
Description=QTrader watch
After=network-online.target
Wants=network-online.target

[Service]
User=desk
WorkingDirectory=/home/desk/QTrader
ExecStart=/home/desk/.local/bin/uv run python -m qtrader watch
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

8. Turn it on with `sudo systemctl enable --now qtrader`, and read what it says with `journalctl -u qtrader -f`.
9. To see the dashboard from your own PC, use an SSH tunnel: `ssh -L 8700:127.0.0.1:8700 -L 8701:127.0.0.1:8701 desk@ADDRESS`.

**The agents.** On a Claude plan you still start each cycle in Claude Code, signed in as yourself on that machine. A local model needs a machine with a graphics card. The API works anywhere and is billed.

**Only one desk at a time.** Stop the watch on your PC before you start the one on the server, or each keeps its own books.
