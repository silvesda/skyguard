# SkyGuard

A small local web app that shows live aircraft on a map and alerts you by sound and voice when one enters or leaves a zone you have drawn.

## Features

- Live aircraft with altitude, speed, track and type, colored by altitude
- Draw zones as an area, a route corridor or a circle, each with its own color and altitude limits
- Tone and spoken alert on every entry and exit, with altitude and the number of aircraft inside
- Announce the flight number, or only "Plane" or "Helicopter"
- Repeats the aircraft inside every 30 seconds while there are one or two
- Flight trails since the aircraft was first seen in the current map view
- Wind arrows for any altitude from the ground up to 12,000 m
- Official drone zones of Switzerland and Liechtenstein, with separate filters for bans, limits over 250 g and airspaces
- Your own drone live on the map, from the telemetry of an EdgeTX radio
- Meters or feet, event log, and a warning when flight data is interrupted

## Requirements

- Python 3 (standard library only, nothing to install)
- A current browser and an internet connection
- For voice alerts: Windows with an English voice. Without one, the browser's own speech is used if available.

## Start

On Windows, double-click `start.bat`, or run:

```
py server.py --open
```

On other systems, use `python3 server.py --open`.

The app opens at <http://localhost:8377>. Click once on the page so the browser allows sound. To stop, close the server window or press Ctrl+C.

## Show your own drone

You need a drone with a GPS module, an ExpressLRS link and an EdgeTX radio such as the RadioMaster Pocket, plus Chrome or Edge on a computer.

1. In the flight controller, enable GPS and telemetry. On the radio, the telemetry page of the model must list a GPS sensor after **Discover new**.
2. In the hardware settings of the radio, set the serial port **USB-VCP** to **Telem Mirror**. To flash the ExpressLRS module later, set it back to **CLI**.
3. Connect the radio by USB and choose **USB Serial (VCP)**.
4. In SkyGuard, click **Connect** under **Drone** and pick the radio.

On Windows, some EdgeTX versions (including 2.12.6) start the serial port with error code 10 in Device Manager. This is [fixed in EdgeTX](https://github.com/EdgeTX/edgetx/pull/8082) after 2.12.6. Until you can update, install the signed "STMicroelectronics Virtual COM Port" driver, version 1.4.0.0 for AMD64, from the [Microsoft Update Catalog](https://www.catalog.update.microsoft.com/Search.aspx?q=VID_0483%26PID_5740): unpack the .cab file with `expand -F:* file.cab folder`, then in Device Manager choose **Update driver** for the **USB Composite Device** of the radio and enter that folder. Tested with a RadioMaster Pocket on Windows 11.

The position stays in your browser and is never sent to the server. Betaflight 4.4 to 2025.12 sends the altitude above the starting point, while aircraft altitudes refer to sea level, so do not compare the two directly.

## Drone zones

The pane **Drone zones** shows the official geographical zones for drones of the Federal Office of Civil Aviation (FOCA), refreshed every two hours:

- **No-fly zones** (red, hatched): forbidden for every drone without a permit
- **Limits over 250 g** (yellow): only for heavier drones, some only above 120 m
- **Airspaces**: control zones (CTR), terminal areas (TMA) and information zones (FIZ)

Click a zone to see the rule, the altitude, the dates and the office that grants permits. Dashed outlines are zones that start later. Outlines are simplified by up to 3 m. Places without a marking are not automatically allowed: the general drone rules always apply, and only the [official map](https://map.geo.admin.ch/?layers=ch.bazl.einschraenkungen-drohnen) counts.

## Run it online, for yourself

The repository contains a [render.yaml](render.yaml) for the free plan of [Render](https://render.com):

1. Create a Render account and connect it to GitHub.
2. Choose **New > Blueprint** and select your copy of this repository.
3. Render asks for `SKYGUARD_PASSWORD`. Enter a new password of at least 12 characters that you use nowhere else.
4. Open the address Render shows and log in. The browser stays logged in for 90 days.

Good to know:

- Without a password the online server does not start. After 10 wrong passwords, logins are blocked for 5 minutes.
- For a second person, add `SKYGUARD_PASSWORD2` under **Environment** in Render, also with at least 12 characters.
- Changing or deleting a password logs out the devices that used it.
- The free plan sleeps after 15 minutes without a visitor. The next visit then takes about a minute.
- Announcements use the voice of your browser. Alerts only work while the page is open and the device is awake.
- Zones and settings stay in each browser. They are not shared between devices.
- Keep the password to yourself: the data sources are for personal use and have rate limits.

## How it works

`server.py` serves `index.html` and fetches the flight data, because the data services do not allow direct requests from a browser. On your computer it listens on `127.0.0.1` only, so it cannot be reached from other computers. Zones and settings are stored in your browser.

## Data sources

| Data | Source |
| --- | --- |
| Aircraft | [adsb.fi](https://adsb.fi), fallback [adsb.lol](https://adsb.lol) |
| World overview | [OpenSky Network](https://opensky-network.org) |
| Wind | [Open-Meteo](https://open-meteo.com) |
| Drone zones and airspaces | [FOCA](https://www.bazl.admin.ch), through [geo.admin.ch](https://www.geo.admin.ch) |
| Map | [OpenStreetMap](https://www.openstreetmap.org/copyright), shown with [Leaflet](https://leafletjs.com) |

These services are free but have their own terms and rate limits. Please check them before any use beyond personal, non-commercial use.

## Not for safety use

Coverage depends on volunteer receivers, and positions can be delayed, wrong or missing. Do not use SkyGuard for navigation, collision avoidance with your drone or any other safety purpose.
