Idea

A Chromium browser runs in a container on the OptiPlex, logged in to Facebook, and watches the
group "Reidas", where drivers post where speed cameras (radars) and police checks are.
A local Ollama model on the same machine reads every new post and pulls out the places.
The service keeps the reports of the last 12 hours. On request in a Telegram chat (/reidai)
it sends a map picture with the radar and police points.

How it works

- fb.py: Playwright Chromium on a virtual screen (Xvfb), visible through noVNC on port 6080 so
  the Facebook login is done once by hand; the profile lives in /data/profile.
  The group is reloaded every ~4 minutes, sorted chronologically. Posts already in the group
  on the very first run are stored as read and never mapped.
- extract.py: Ollama structured output -> [{kind, street, cross_street, landmark, city, direction}].
  Kinds: trikojis (mobile speed radar, a point), reidas (police stopping cars for documents and
  sobriety, a point), nezymetas (unmarked police car, drawn as a line along the street it was seen
  on: geo.street_line), gone. Each entry of the list under the map links to its post.
- geo.py: intersections and "landmark on street" from streets.json (OSM roads and places of the
  Vilnius area, built by build_streets.py from Geofabrik); else Nominatim, cached.
- reidai.py: worker + Telegram bot threads; mapimg.py draws OSM tiles and numbered markers.
- A post saying the radar is gone ("nebėra") clears reports within gone_radius_m.
