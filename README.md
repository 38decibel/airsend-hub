# Home Assistant App: AirSend-Hub

All-in-one AirSend box controller for Home Assistant: device inclusion, MQTT bridge and web UI in a single app.

![Supports aarch64 Architecture][aarch64-shield] ![Supports armhf Architecture][armhf-shield] ![Supports arm Architecture][arm-shield] ![Supports x86_64 Architecture][x86_64-shield] ![Supports x86 Architecture][x86-shield]

## About

You can use this app (formerly known as add-on) to use the AirSend (RF433) or AirSend Duo (RF433 & RF868) in local mode. An Airsend box device is created in MQTT. Each newly discovered device is pushed as a new device and linked to Airsend box. For more information, please see [devmel].

## ✨ Features

This app is a ground-up rebuild of the Airsend integration and the Airsend addon for Home Assistant, focused on a self-service experience that doesn't require editing YAML by hand. It also added some news features :

- **Guided device inclusion via the UI** — a step-by-step Ingress wizard lets you pick a brand, listen for RF events, and confirm the detected device, with or without a physical remote in hand. No manual `airsend.yaml` editing required to add a device.
- **No auto-include, no surprises** — nothing is created in Home Assistant without explicit user confirmation. Every detected candidate is reviewed before it becomes an entity.
- **MQTT discovery, not YAML mapping** — entities are created and updated through Home Assistant's native MQTT discovery, so there's no `type` code to look up and no app restart needed after adding a device.
- **One RF element, one HA device** — each button, shutter, or switch is exposed as its own Home Assistant device (with `via_device` pointing to the AirSend box), following the same hub-and-child-device pattern as Zigbee2MQTT or Z-Wave JS UI — instead of being buried as an entity under a single monolithic integration device.
- **`airsend.yaml` import, if you have one** — devices already defined for the official integration can be imported and reviewed through a preview screen with conflict detection, so migrating existing setups doesn't mean starting from scratch.
- **Editable/removable devices from the UI** — every device can be renamed, reconfigured, or deleted directly from the Ingress panel, no file editing involved.
- **Invert and virtual state for cover** - thick invert option if your device is wired inverse, and adjust the up/down travel time to have theorical state.
- **Raw RF capture page (advanced)** — a diagnostic page in the Ingress panel to listen to the radio with full control of the CC1101 settings (frequency, data rate, deviation, bandwidth, modulation, sync word, or the 47 raw registers), with built-in presets, your own saved presets, optional decoders (sync-word search, La Crosse IT+, Somfy RTS) and a history of the last 50 captures. Receive only: nothing is transmitted. While a capture runs, normal listening is stopped and commands are refused; listening resumes automatically when it ends.

> [!WARNING]
> **Rolling-code protocols are not fully supported yet.** Counter/pairing
> synchronization for rolling-code protocols (flagged as such throughout the
> UI) is still under active development and does not work reliably today.
> Adding this kind of device is currently expected to be **incomplete**:
> commands sent to it may fail, and it may need a manual resync later once
> this feature lands. Non-rolling-code protocols are not affected.

## 📸 Screenshots

A quick visual tour of the Ingress UI. Full step-by-step captures for each flow are inlined further down, in [How to use](#how-to-use) and [How to import airsend.yaml](#how-to-import-airsendyaml-from-the-official-app).

<p align="center">
  <img src="images/screenshots/01-home.png" width="260" alt="Device list home screen">
  <img src="images/screenshots/08-branchA-listen-candidates.png" width="260" alt="RF listening candidates">
  <img src="images/screenshots/23-import-preview-table.png" width="260" alt="YAML import preview table">
</p>

> The screenshots throughout this README were captured against a mocked backend for documentation purposes (no real AirSend box involved) — the UI itself is the real, unmodified Ingress panel.

## Installation
<p align="center">
    <a href="https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2F38decibel%2Fairsend-hub">
        <img src="https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg" alt="Open your Home Assistant instance and show the add apps repository dialog with a specific repository URL pre-filled.">
    </a>
</p>

## How to use

To get the app running:

0. If needed, uninstall the official `hass_airsend-addon` and the
   official `hass_airsend` integration first, to avoid both apps
   controlling the same AirSend box and to delete  the entities created in the past. It is to avoid new naming with `..._2` beacause they will be recreated by this new app with same name following devices names in airsend.yaml file. By this way you can keep automation or scene !

1. Fill 'Boxes Airsend' fields in configuration tab
2. Optional: add MQTT informations to connect an external MQTT broker. Leave blank will use the built-in MQTT broker of HA.
3. Run the app
4. Check your MQTT broker to see the AirSend device.
5. Devices already known to the app (e.g. imported from a previous setup) are automatically discovered by Home Assistant as covers, switches, or other entities via MQTT.
6. To add a new device, open the **AirSend** web user interface (Ingress UI). You'll be asked how you want to add it. See below for import airsend.yaml file.

   <p align="center"><img src="images/screenshots/02-wizard-branch-choice.png" width="320" alt="Choice between remote-based inclusion and manual inclusion"></p>

7. Choose the inclusion method depending on what you have on hand:

   - **With the original remote**: select it from the catalog, then follow the on-screen steps to trigger the RF listening window and press the remote's button.

     <p align="center">
       <img src="images/screenshots/04-branchA-catalog-suggestions.png" width="240" alt="Brand search suggestions">
       <img src="images/screenshots/05-branchA-catalog-selected-rollingcode.png" width="240" alt="Brand selected, rolling-code warning shown">
       <img src="images/screenshots/07-branchA-listening-inprogress.png" width="240" alt="RF listening in progress">
     </p>
     <p align="center">
       <img src="images/screenshots/08-branchA-listen-candidates.png" width="240" alt="Detected RF candidates">
       <img src="images/screenshots/10-branchA-kind-filled.png" width="240" alt="Device type and name selection">
       <img src="images/screenshots/11-branchA-done.png" width="240" alt="Device added confirmation">
     </p>

     If you don't know the brand or protocol at all, use **"Skip this step (generic 433MHz search)"** as a last resort — it listens for any 433MHz frame, unfiltered.

     Some brands expose more than one protocol (e.g. a box that supports both a proprietary and a standard mode); in that case you'll be asked to pick one before continuing:

     <p align="center"><img src="images/screenshots/14-branchB-protocol-picker.png" width="320" alt="Multiple protocols available for a brand"></p>

   - **Without the remote**: enter the channel source manually. This value isn't guessable — it has to come from an existing export (e.g. a cloud/YAML import) or an earlier RF capture.

     <p align="center">
       <img src="images/screenshots/16-branchB-manual-empty.png" width="240" alt="Manual channel source entry">
       <img src="images/screenshots/17-branchB-manual-filled.png" width="240" alt="Manual channel source filled in">
       <img src="images/screenshots/18-branchB-kind-filled.png" width="240" alt="Device type and name for manual inclusion">
     </p>

     If a conflict is detected (HTTP 409), the addon will warn you again before proceeding — see [the known limitation above](#-features) — you can still continue at your own risk, knowing the inclusion will likely be incomplete:

     <p align="center"><img src="images/screenshots/19-branchB-rollingcode-warning.png" width="320" alt="Rolling-code risk warning with override button"></p>

8. Once included, the new device appears automatically in Home Assistant via MQTT discovery — no restart required.
9. Repeat step 6-8 for each additional device.

## How to import airsend.yaml from the official app

If you were previously using Devmel's officials app and integration, you can
import your existing devices instead of re-configuring them from scratch.

1. Locate your `airsend.yaml` file. It is stored in your Home Assistant
   main config folder (the same folder as `configuration.yaml`), and it
   must remain at the root of that folder (not in a subfolder).
2. Open the **AirSend** web user interface (Ingress UI).
3. Go to the **Import** section. If `airsend.yaml` is found in your config
   folder, it's detected automatically — click **Use this file** to load it.
   Otherwise, choose one of the two manual options:
   - **Upload file**: select your `airsend.yaml` directly.
   - **Paste content**: open `airsend.yaml` in a text editor, copy its
     content, and paste it into the text field provided.

   <p align="center">
     <img src="images/screenshots/21-import-detect-banner.png" width="280" alt="airsend.yaml auto-detected banner">
     <img src="images/screenshots/22-import-textarea-filled.png" width="280" alt="YAML content loaded into the textarea">
   </p>

4. Confirm the import. Devices found in the file are added to this app's
   device list and will appear in Home Assistant via MQTT discovery.

   <p align="center"><img src="images/screenshots/23-import-preview-table.png" width="380" alt="Import preview table with new / conflict / unknown protocol rows"></p>

   Each row can be included or excluded, and its domain/kind reassigned, before you commit. Rows with a protocol this app doesn't recognize are flagged `unknown_protocol` and excluded by default.

5. Review the imported devices in the AirSend panel — some fields (e.g.
   friendly names) may need adjustment depending on differences between the
   official app's format and this app's device model.

   <p align="center"><img src="images/screenshots/24-import-result.png" width="320" alt="Import result summary"></p>

### App configuration

```yaml
boxes:
  - localip: fe80::dcf6:e5ff:feXX:XXXX #Local IP written on the label under the box
    password: PASSWORD #Password written on the label under the box
    ipv4: 192.168.XXX.XXX #IPv4 given by your router
    gw: true
    name: AIRSEND_XXXXX #Name that will be created in MQTT
```
### Option: `system` (optional)

```yaml
system:
    log_level: ERROR # Allowed values: `ERROR`,`WARNING`,`INFO`,`DEBUG`
```

### Option: `MQTT` (optional)

```yaml
mqtt:
    host: core-mosquitto
    port: 1883
    ssl: true
    username: user
    password: passwd
```

## Third-party components & licensing

### AirSendWebService binary (Devmel)

This app downloads and executes the `AirSendWebService` binary at build
time from [Devmel]'s official distribution URL. It is used unmodified, solely
through its local HTTP API, under the terms of the Devmel SDK license
(see [`./THIRD_PARTY_LICENSES/DevmelSDK.txt`](./THIRD_PARTY_LICENSES/DevmelSDK.txt)).

This app is an independent, community-built project. **It is not
officially affiliated with, endorsed by, or supported by Devmel.** Devmel's
own official app is
[`hass_airsend-addon`](https://github.com/devmel/hass_airsend-addon), and
their custom integration (HACS) is
[`hass_airsend`](https://github.com/devmel/hass_airsend).

Per that license, the binary is provided **as-is**, without warranty or
guaranteed support from Devmel. Issues in this app's own code can be
reported via this repository's issue tracker; issues intrinsic to the RF
gateway firmware or the binary itself are outside this project's control.

[devmel]: https://devmel.com/

[aarch64-shield]: https://img.shields.io/badge/aarch64-yes-green.svg
[armhf-shield]: https://img.shields.io/badge/armhf-yes-green.svg
[arm-shield]: https://img.shields.io/badge/arm-yes-green.svg
[x86_64-shield]: https://img.shields.io/badge/x86_64-yes-green.svg
[x86-shield]: https://img.shields.io/badge/x86-yes-green.svg