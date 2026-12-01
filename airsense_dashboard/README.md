# AirSense Dashboard

A local Home Assistant app (add-on) for displaying ResMed AirSense 10 SD-card data. It reads summary values from `STR.edf` and charts the recordings under `DATALOG`. The dashboard labels each noon-to-noon therapy night by its ending date using the CPAP's own clock.

## Install from GitHub

In Home Assistant OS, go to **Settings → Apps → Install app → ⋮ → Repositories**. Add `https://github.com/1972rx2/AirSense-Dashboard`, then install and start **AirSense Dashboard**. Select **Open Web UI** to view it.

## Install from a local copy

1. Use Home Assistant OS with Supervisor. Extract this ZIP into the Supervisor local add-ons directory so that `/addons/airsense_dashboard/config.yaml` exists. The Samba app exposes this directory as **local_apps** in current versions and **addons** in older versions.
2. In **Settings  Apps** (called **Add-ons** in older releases), open the store, reload the store from its menu, and install **AirSense Dashboard** under the local apps section.
3. Start it, open **Web UI**, and optionally enable **Show in sidebar**.

## First import

Copy `STR.edf` and the entire `DATALOG` folder from an AirSense 10 SD-card backup into `/share/airsense_import/` on Home Assistant. Select **Sync now** after the files finish copying. The cards show any available machine-reported values. The trend shows up to 14 recorded nights. Point at a graph for a sample value or event label. Waveform charts show a downsampled overview. Readings are for reviewing your recordings.

## Import from an Unraid SMB share

Open the gear icon in AirSense Dashboard and enter the Unraid hostname or IPv4 address, an SMB path such as `backups/CPAP`, and your credentials. You can also leave Server blank and enter a full path such as `\\unraid\backups\CPAP`. A share name by itself still selects the root. Use an SMB account with read access. Copy `STR.edf` and the `DATALOG` folder directly into the selected folder. Select **Test connection** to verify that the summary can be opened and the folder can be listed, then **Save** and **Sync now**. Saved settings persist across restarts and are reused for manual and scheduled syncs. The dashboard connects directly over SMB, so this method needs no Home Assistant network-storage mount. The password stays in the app's local data and is never returned to the dashboard. The WebDAV and mounted-share import methods are also available.

## FYSETC Wi-Fi reader

The connection expects FYSETC firmware that provides WebDAV directory listings and file downloads. Connect the reader to your local Wi-Fi using the instructions for its exact board and firmware. A direct example for the configuration field `webdav_url` is `http://192.168.1.60/` (replace this address with the reader's actual address, port and path). The reader must expose the SD card root. Test the reader with a spare card away from the AirSense first, then verify that the AirSense can still write its normal files and that the reader stays reachable when therapy is stopped. Board variants, power and shared SD access can affect compatibility.

The importer sends only WebDAV PROPFIND listings and GET downloads. Schedule sync for a time you are normally finished with therapy. The default is 10:00 in Australia/Melbourne. If the app starts after the scheduled time, it attempts that day's import shortly after startup. After setting the URL and restarting the app, select **Sync now** while the machine is idle to check the connection. If WebDAV is unreachable, manual import remains available. No reader firmware change is required for a working WebDAV board.

`history_days` limits how far back a WebDAV sync looks for detailed recordings. The summary imports the full available `STR.edf`. Imported detail files are retained in add-on data. Manual imports can supply older recordings. Keep a backup of your original SD card. AirSense card data and the local MQTT payload contain personal health information. Keep the reader and broker on your trusted network.

## Home Assistant MQTT

Enable the Home Assistant MQTT integration and use an existing broker. For a standard Home Assistant Mosquitto Broker app, set `mqtt_host` to `core-mosquitto`, `mqtt_port` to `1883`, and enter your broker credentials. Set the host to your broker's LAN address if it runs elsewhere. Restart this app after changing its configuration and run a sync.

The add-on publishes Home Assistant discovery records under `homeassistant/sensor/` and the newest available machine summary as retained JSON to `airsense_dashboard/nightly`. The payload contains `night`, `ahi`, `minutes`, `leak95` and `pressure95`. Missing metrics are null. Historical charts are read in the web UI. The broker's Home Assistant device is listed as **AirSense Dashboard**. Clear `mqtt_host` to use the dashboard by itself.

For an ESPHome display already connected to Home Assistant via the native API, import the discovered MQTT sensor entities into ESPHome as Home Assistant sensors. Check their actual entity IDs under the AirSense Dashboard device. This keeps the SD card and EDF parsing on the add-on. FYSETC firmware and ESPHome device firmware are independent.

## Compatibility

The source targets amd64 and aarch64. The parser handles conventional uncompressed EDF and EDF+ recordings and known AirSense 10 signal labels. Missing metrics or channels display as unavailable. Reader firmware revisions and machine file variants require hardware validation.

- [FYSETC SD-WIFI firmware and setup](https://github.com/FYSETC/FYSETC-SD-WIFI)
- [Home Assistant ingress documentation](https://developers.home-assistant.io/docs/apps/presentation/)
