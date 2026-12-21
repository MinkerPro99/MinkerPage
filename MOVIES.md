# Private Movies
From MinkerPage's launcher, enter `movies`. The page uses the existing MinkerCalendar account and only the authenticated MinkerPro99 username is authorized by the backend. Every media endpoint rechecks the unexpired token against the database. Media is not cached by the service worker or stored in Git.

Default private data path: `~/.local/share/minker-movies` **of the Python API user** (outside httpdocs). Override via `MINKER_MOVIES_DIR` in the API environment; it must never be in a public directory. The directory is created when the owner first accesses the library. Put legally acquired MP4/WebM/MKV/MOV/M4V files under its `library/` subfolder; series episode names should contain e.g. `S01E02`, inside folders named for the show. Browser-native playback requires compatible video/audio codecs (MP4 H.264/AAC or WebM generally works); other files may need downloading to play locally.

The included catalog contains open licensed Blender films and two Caminandes episodes. It requests no media on page load. Download to PC transfers the file without server storage; Save on server starts a single explicit background transfer. Watch only plays files already on server and supports seeking; Remove server copy is shown only for app-managed saved files. No auto-resume after a worker restart.

For more authorized direct video URLs the server operator may add a private `catalog.json` list:
```json
[{"id":"my-movie","title":"My movie","type":"movie","source":"Authorized source","url":"https://your-approved-media-host.example/movie.mp4"}]
```
Additional source hosts are opt-in via comma-separated `MINKER_MOVIES_SOURCE_HOSTS`; use only trusted rights-cleared HTTPS hosts. The server never accepts arbitrary URLs from a browser or follows redirects. Series catalog entries can include `series`, `season`, and `episode`. Local and catalog files are outside webroot.

Limits: 20 GiB combined media quota by default (`MINKER_MOVIES_QUOTA_GIB`), 8 GiB per remote download, at least 5 GiB free disk reserve, one server save at a time. No API keys or extra dependencies beyond the current Flask/requests stack. A Plesk/Passenger process restart may interrupt a save; the status reports interruption and the owner can choose to retry.

Open film sources and attribution: [Big Buck Bunny](https://commons.wikimedia.org/wiki/File:Big_Buck_Bunny_alt.webm), [Sintel](https://commons.wikimedia.org/wiki/File:Sintel_movie_4K.webm), [Gran Dillama](https://commons.wikimedia.org/wiki/File:Caminandes,_Gran_Dillama_-_Blender_Foundation.webm), [Llamigos](https://commons.wikimedia.org/wiki/File:Caminandes_3_-_Llamigos_-_Blender_Animated_Short.webm). All © Blender Foundation, released under the license shown in each item and source page.
