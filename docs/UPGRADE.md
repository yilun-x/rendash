# Upgrade to Rendash 0.4.0

1. Finish existing uploads, downloads and renders. Record the current Blender executable, task storage and output folders. Keep the old add-on and node ZIPs. Stop the old node via **Stop node** in Setup or the idle tray's **Exit Rendash**. Back up the node configuration and job metadata while stopped. Keep output folders and their hidden markers in place.
2. Extract `rendash-node-0.4.0.zip` to a new permanent directory. Start **Rendash Setup.cmd** under the same Windows account with the original task storage. Check the detected Blender version and GPU. If login startup was enabled, turn it off and back on to update the launch path. Do not run both versions against the same storage.
3. In Blender install `rendash-addon-0.4.0.zip` via **Preferences → Add-ons → Install from Disk**, enable it and reopen Blender. Keep existing preferences. Use **Reconnect** or the existing pairing procedure. Test a small scene before sending production work.
4. Old results remain accessible. Old tasks without frame records cannot be automatically repaired. Fresh renders create reusable snapshots. Never manually remove a job that owns a shared snapshot.

## Roll back

Finish or explicitly cancel new transfers and jobs first. Stop 0.4.0, keep its job data and render directories intact, and restore the previous program directory and add-on ZIP. If a custom cache limit was added, restore the backed-up configuration for the previous version. Check the startup shortcut again. Do not point an old worker at pending 0.4.0 jobs or use it to resume snapshots. Leave new transfer records in the Blender configuration folder for 0.4.0. Rollback does not require deleting any images.
