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

## How it works

`server.py` serves `index.html` and fetches the flight data, because the data services do not allow direct requests from a browser. It listens on `127.0.0.1` only, so it cannot be reached from other computers. Zones and settings are stored in your browser.

## Data sources

| Data | Source |
| --- | --- |
| Aircraft | [adsb.fi](https://adsb.fi), fallback [adsb.lol](https://adsb.lol) |
| World overview | [OpenSky Network](https://opensky-network.org) |
| Wind | [Open-Meteo](https://open-meteo.com) |
| Map | [OpenStreetMap](https://www.openstreetmap.org/copyright), shown with [Leaflet](https://leafletjs.com) |

These services are free but have their own terms and rate limits. Please check them before any use beyond personal, non-commercial use.

## Not for safety use

Coverage depends on volunteer receivers, and positions can be delayed, wrong or missing. Do not use SkyGuard for navigation, collision avoidance or any other safety purpose.
