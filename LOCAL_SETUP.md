# Free local Trade-AI environment

This runs the current Trade-AI dashboard and Python API on your own computer. It does not require Render, a paid hosting plan, or TopstepX API access. The computer must stay awake and connected to the internet while it runs.

## Windows

1. Install Python 3.11 or newer from https://www.python.org/downloads/ if it is not already installed. During setup, enable **Add Python to PATH**.
2. Download the repository ZIP from GitHub and extract it, or clone the repository.
3. Open the extracted `Trade-AI` folder.
4. Double-click `run_local_windows.bat`.
5. Wait for dependency installation, then open http://127.0.0.1:8000 on that computer.

## macOS

1. Install Python 3.11 or newer if needed: https://www.python.org/downloads/
2. Download/extract the repository or clone it.
3. Open Terminal, change directory into the `Trade-AI` folder, then run:
   ```bash
   chmod +x run_local_mac_linux.sh
   ./run_local_mac_linux.sh
   ```
4. Open http://127.0.0.1:8000 on that computer.

## Monitor from an iPhone on the same Wi-Fi

1. Leave the Python server running on the computer.
2. Find the computer's local IPv4 address:
   - Windows: open Command Prompt and run `ipconfig`; use the IPv4 Address for the active Wi-Fi adapter.
   - macOS: System Settings → Wi-Fi → Details, or run `ipconfig getifaddr en0` in Terminal.
3. On the iPhone connected to the same Wi-Fi, open Safari and visit `http://COMPUTER-IP:8000` (replace COMPUTER-IP with the address found above).
4. If the computer asks whether Python may accept local network connections, allow it on the private/home network.

Do not expose port 8000 to the public internet or configure router port forwarding. Same-Wi-Fi access is intended for this first test. If the page does not load, check the computer firewall and confirm both devices are on the same Wi-Fi.

## What this setup does and does not do

- The current app provides charts, read-only YM breakout/retest analysis, and historical backtesting.
- The separate persistent paper-trading ledger and automatic paper-trade loop are the next development step; do not treat the current dashboard as already paper trading.
- No broker orders are sent. No TopstepX API key is needed for this local setup.
- Yahoo Finance YM data is a free research feed, but it can be delayed, incomplete, or unavailable. We will use it only for development and paper simulation, never as proof of execution-quality fills.
- The computer must remain on for live candle polling. The local SQLite database is stored on that computer and can retain the paper-trade history between sessions.
- Keep API keys out of GitHub and never paste them into chat.
