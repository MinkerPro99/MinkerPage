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

## Browse gallery

The Browse tab queries the Internet Archive's public-domain-labelled classic film,
animation, silent film and classic television collections. Search results are
paginated (24 at a time); only thumbnail images and JSON metadata load on
browse. The item page links to the archive's own rights declaration. Results
are archival titles/records, not a catalogue of current paid streaming services;
multiple records/collections may cover the same film. A title can have multiple
videos; an explicit download selects a compatible video file, not an entire
series. A listed title may not offer a suitable public video file.

An item must explicitly declare a recognized public-domain mark/dedication and
be in an approved collection, unrestricted, with a browser-compatible public
MP4/WebM file under the current size limit. This is rechecked against item
metadata when first downloading or saving. No DRM or restricted files are
accessed; archive declarations are not an independent worldwide rights
determination. Actual downloads follow only validated official Archive CDN
redirects. Server-saved archive entries are indexed locally by private metadata;
they remain available on the On server tab without contacting the Archive.

Resolution and runtime are displayed from the Archive's file metadata where
available. The starter catalog uses verified source dimensions/durations; the
browser asks for missing Archive format metadata only for visible cards, two
requests at a time. Unknown values stay unknown rather than probing or
downloading a movie automatically.

## Discover (commercial movie and TV metadata)

Discover is the default tab. It combines a few verified official title links,
the current Apple TV Swiss movie chart, TVmaze show metadata, and Wikidata
film searches. All these cards are **metadata / legal viewing links only**:
there is no Download, Save, or Watch action on commercial discovery records,
and no backend path that resolves them to media files. The provider or a
Swiss availability search determines whether streaming, rental, purchase,
or cinema is available. Links are not evidence of a free video file.
Promotional artwork is shown alongside the relevant provider link; source
attribution accompanies each card. Missing technical metadata is not guessed.

Free Archive's thumbnails now use an authenticated same-origin proxy so the
browser need not contact Archive directly. The proxy retrieves only validated
JPEG/PNG/WebP/GIF artwork from fixed official Archive paths, with size and
timeout bounds, a small memory cache, and no video fetch. All movie downloads
and saved-file streaming continue to use the original owner-only manual routes.

## Manual Usenet bridge (optional)

The owner-only Usenet tab is disabled until the API operator configures a
private `usenet-settings.json` file at the media root (mode 0600, API user
ownership, never in Git or httpdocs). Example shape (placeholders only):

```json
{"api_key":"YOUR_LOCAL_SABNZBD_API_KEY","indexer_hosts":["api.your-approved-indexer.example"]}
```

SABnzbd must run version 5.2 or newer on server loopback port 18080 with a
passive Newznab-compatible indexer configured in Settings > Indexer Search.
Use only sources permitted for your intended private use; disable RSS,
automatic requests, post-processing scripts and posting. Leave External
internet access at No access; no new router forwards for SABnzbd. The bridge
uses the local SAB search and queue APIs only. Search requires an explicit
button click, and queue submission requires a separate explicit confirmation.
No search result URL or API key is sent to the browser. Result IDs expire
within ten minutes and are single-use. The NZB must come from the operator's
exact HTTPS host allowlist without redirects, satisfy size and XML checks,
and fit an empty queue and the free-disk reserve. The maximum per result is
8 GiB; this is not a guarantee of the final unpacked size. Password-protected
results and unsupported/unknown sizes are excluded. Actual transfers are
performed by SABnzbd in its existing isolated staging directory.

Completed files are not imported automatically. Review and malware-scan them
before moving approved video files to the shared Jellyfin library. This helps
reduce exposure but cannot guarantee file safety. No personal movie files,
NZBs, source credentials, or search cache belong in Git. The optional bridge
uses the existing Flask and requests dependencies, with no new service or
external access to SABnzbd. If an enqueue response is uncertain, inspect the
queue instead of retrying automatically.
