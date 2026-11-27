# Open the dashboard on your phone (same Wi‑Fi)

The dashboard is reachable from your phone only while the phone and this PC are on the same home Wi‑Fi. It is not on the internet.

## 1. Start the server on your PC

```
python server.py
```

The startup banner prints both addresses, for example:

```
  This computer:  http://localhost:5050
  Phone (same Wi-Fi):  http://192.168.1.23:5050
```

## 2. Open it on your phone

Type the "Phone" address into Safari or Chrome on your phone. Add it to your home screen (Share → Add to Home Screen) so it opens like an app.

If the banner's address doesn't work, find your PC's IP yourself: open Command Prompt, run `ipconfig`, and look for **IPv4 Address** under your **Wi‑Fi** adapter (usually `192.168.x.x` or `10.x.x.x`).

## 3. Windows Firewall (first run only)

- When Windows asks whether to allow Python, tick **Private networks** only and click Allow. Leave Public unticked.
- Your home Wi‑Fi must be set to **Private**: Settings → Network & internet → Wi‑Fi → (your network) → Network profile type → Private.
- If you clicked Cancel earlier or the phone still can't connect, run this once in an **administrator** Command Prompt:

  ```
  netsh advfirewall firewall add rule name="TPM Dashboard (LAN)" dir=in action=allow protocol=TCP localport=5050 profile=private remoteip=localsubnet
  ```

  To undo it: `netsh advfirewall firewall delete rule name="TPM Dashboard (LAN)"`

## Keeping it private

- Never port‑forward 5050 on your router. The server also refuses any visitor whose address isn't on your home network, as a backstop.
- Don't run it on public Wi‑Fi (coffee shops, hotels). To keep it on this PC only, start it with `set TPM_HOST=127.0.0.1` then `python server.py`.
- The code‑editing Admin tools only work on the PC itself (`http://localhost:5050`), so a device on your Wi‑Fi can't rewrite the server's code.
- Project files like `jobs.db`, `profile.yml` and `linkedin_session.json` are no longer downloadable from the server. Before this change, anyone on the Wi‑Fi could fetch them by URL.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Phone page never loads | Check the phone is on Wi‑Fi (not cellular) and on the same network as the PC; re-check the firewall step. |
| Page loads but numbers stay blank | Hard-refresh. The dashboard now calls the server at whatever address you opened it from. |
| "LAN access only" | You're coming from outside the home network (e.g. cellular or VPN on the phone). Turn the VPN off. |
| Works one day, not the next | Your PC's IP changed. Use the new address from the banner, or reserve the PC's IP in your router's DHCP settings. |
