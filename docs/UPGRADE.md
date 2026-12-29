# Upgrade the Windows node to 0.4.1

1. Wait for any transfers and renders to finish. Right-click the old icon near the clock and choose **Exit Rendash**. You can also use **Stop node** in the old Setup. Keep the old folder as a backup.
2. Extract the entire `rendash-node-0.4.1.zip` to a new permanent local folder. Open **Rendash.exe** under the same Windows account. Keep the executable and the rendash_node folder together. Existing configuration, pairing, jobs and output folders stay in place.
3. Look for the R icon near the clock or under **Show hidden icons**. Click for Dashboard. Right-click for Settings or Exit. Existing setups go straight to the tray. Only first use and recovery require Setup.
4. If you previously enabled **Start Rendash when I sign in**, the new node replaces its old Startup batch file after successful startup. It uses the current user's Windows Run entry, with no administrator rights needed. Update any shortcuts you made yourself. To turn off sign-in startup, clear the checkbox in Settings.
5. Keep the 0.4.0 add-on or install the matching 0.4.1 add-on for the new icon. Test a small scene before production work.

## Troubleshooting

- A console means an old batch file or shortcut is still launching. Check the target of your shortcut. If you see two sign-in entries, open Windows Startup Apps and the Startup folder and review any custom launchers.
- If the saved connection is unavailable at sign-in, the node waits for the configured network. Reconnect to your LAN or Tailscale, then check **Listen on IP** in Advanced settings.
- If the executable cannot find Python, install Python 3.10 or newer with Tcl/Tk and the Python launcher. Keep the full ZIP contents together.
- To roll back, disable launch at sign-in in the newer Settings, wait for jobs to finish, exit the node and reopen the previous 0.4.0 folder. Re-enable sign-in there if desired. Do not run two nodes against one task folder.
