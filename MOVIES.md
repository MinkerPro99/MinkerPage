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

## Optional media helper: auto-import and H.265

The media helper runs as the existing unprivileged `minkerpro99` Linux user,
with no network and a private mode-0600 Unix socket. It does not run inside the
root web/API process. Only explicitly requested Usenet jobs may be tracked:
if the helper is online, Screenroom selects `screenroom-complete.py` for that
one SABnzbd job. The post-processing script records a success/failure marker
in a separate hidden staging directory. The helper imports only recognized real
video files from the tracked job when post-processing succeeded; scripts,
archives, executables, symlinks and ambiguous series names are not imported.
No search, download or compression is automatically triggered. Completed
movies are published with a no-overwrite hard link and only then removed from
staging, leaving no duplicate media data. Existing staged downloads are not
automatically imported. Failed or ambiguous files are held and reported. If
ClamAV is installed, a successful scan is required; files beyond its configured
2,000 MiB limit or scans that fail are held. Without ClamAV, file-structure
checking is not malware scanning and cannot imply that a video is safe.

Install on the server only after reviewing the unit and scripts. Host `ffmpeg`
and `ffprobe` are required. Do not grant the API or helper access to Docker's
socket. The existing read-only MinkerPage bind mount remains unchanged.

```bash
mkdir -p -m 700 "$HOME/.local/share/screenroom-helper" \
  "$HOME/.local/share/screenroom-usenet/downloads/.screenroom-completed" \
  "$HOME/.local/share/screenroom-usenet/config/scripts"
BASE=/var/www/vhosts/minkerpage.ch/httpdocs
sudo install -m 0644 "$BASE/screenroom_helper.py" /usr/local/lib/screenroom_helper.py
sudo install -m 0644 "$BASE/screenroom-helper.service" /etc/systemd/system/screenroom-helper.service
sudo install -o "$(id -u)" -g "$(id -g)" -m 0755 "$BASE/screenroom-complete.py" "$HOME/.local/share/screenroom-usenet/config/scripts/screenroom-complete.py"
sudo systemctl daemon-reload
sudo systemctl enable --now screenroom-helper.service
sudo systemctl status screenroom-helper.service --no-pager
```

In SABnzbd Settings → Folders, set **Scripts Folder** to `/config/scripts`.
Do not set any default/category script or RSS feed. Screenroom sets the marker
script only for a job the owner confirms while the helper is ready. If auto-import
is not ready the download either stays in staging or displays an error before
submission. No public port is added. Remove the local service/marker script to
disable the helper without removing media or the existing private library.

The explicit **Compress to H.265** action accepts only an approved video already
in the shared library. It uses software x265, one CPU-limited background job at a
time (1080p or smaller, SDR, 8-bit). Audio/subtitle tracks are copied, duration and
codec are validated before a smaller `[HEVC].mkv` is published. Originals are always
kept; no batch job, automatic replacement or deletion. Check compressed playback
in Jellyfin before removing the original yourself. Unsupported files or outputs
that are not smaller are held back. Encoding is capped at eight hours and stops
if the free-disk reserve is reached. It does not resume after restart.

Usenet search posters use metadata from Wikimedia Commons and TVmaze with source
links and only attach when the release title/year matches. No raw Usenet URLs,
keys or release details are sent to metadata providers. Unmatched records have a
placeholder. Optional, non-commercial TMDB metadata is supported when the API
operator supplies their own API Read Access Token in the private media-root
`tmdb-token.txt` (0600, API user ownership). TMDB artwork is credited and the
approved TMDB logo and non-endorsement notice appear when TMDB is used. No key
is sent to the browser or committed to Git.

The **Delete** action is available for a selected video in the shared library
when the current helper version is installed. It requires the owner login and
explicit confirmation, revalidates the selected file against the private media
root, and removes only that regular video file (not its folder, unrelated files,
PC copies, or a separate H.265 copy). Active compression of that video blocks
deletion. There is no automatic deletion and no undo. The public API still uses
its read-only library mount; the non-root helper performs the deletion. After
updating the helper, restart it only when no compression/import is underway.

Screenroom's compact search and library views show active SABnzbd jobs in a
live download tray (and the matching search result while it remains visible).
The read-only queue request returns only sanitized job IDs, titles, progress,
size, ETA and aggregate speed. It checks recent local history when the queue
is empty to distinguish completed jobs from failed ones; a completed transfer
is not shown as an imported video until the media helper confirms it. The
browser checks about every 2.5 seconds while downloading and less frequently
when idle, pausing when the tab is hidden. This does not initiate searches or
transfers, and never sends credentials to the browser.

## Private discovery, requests, and playback history

Screenroom keeps canonical TMDB keys (`movie:<id>`, `tv:<id>`) separate
from the shared verified media library. TV season and episode details come
from TMDB metadata only; Play appears for the exact matching local episode
after verified Full HD+ media is visible. The browser refreshes library
availability every 30 seconds when idle and more frequently during transfers.

Request adds a durable owner-only wishlist entry, scoped to a title, season,
or episode. The Catalog's Requested filter shows those entries; Remove request
removes only the wishlist record, never the media. An explicit Request in the
current UI starts the existing single-job downloader when the exact identity
has a fixed reviewed authorized source meeting the selected Full HD+/4K and
optional maximum size preference. Other requests record No eligible source;
the catalog itself does not initiate discovery or transfers. Request attempts,
verified import status and actionable failures are persisted. Busy or failed
requests can be retried by a separate explicit click; no automatic resubmission
or external release search occurs. Legacy wishlist-only API calls still do not
start media acquisition. No new indexer or automatic release search is added.

Seerr is optional. To show its existing availability and request status in
the detail dialog, place the operator's Seerr API key in the private media
root as `seerr-token.txt` (0600, owner of API process). The backend accesses
only the fixed localhost Seerr movie/TV detail GET endpoints, projects
the exact identity and status, and never forwards API keys, users, URLs,
or credentials. Seerr state alone never makes a title playable or downloadable;
the local file remains authoritative. No Seerr request submission or approval
is performed by Screenroom. For a completed, exact reviewed-source request
whose file was verified, Screenroom can issue one targeted Jellyfin metadata
notification and, after Jellyfin indexes that same file, one Seerr library
sync. These metadata-only notifications are rate-limited and never trigger
an acquisition request, modify service settings or publish media. Existing
library watchers and scheduled scans remain the fallback. The Seerr trial
can remain independently accessible over the SSH tunnel.

Watch history stores resume positions for exact validated local file IDs in
a private SQLite database. The Library's Watch history filter lists still
available items, and playback resumes using the browser's video player.
Existing sibling .vtt or .srt captions (matching the video stem, with an
optional language suffix) are served privately, with UTF-8 SRT converted
to WebVTT. Captions and browser-supported audio track selection remember
language preferences on that device. Audio switching depends on the
browser and actual tracks; this release does not transcode media via Jellyfin
or retrieve subtitles from outside services.

All new state is in the existing private media root; no service restart
beyond the normal deployed MinkerPage API is necessary. No new public port,
file organizer, automatic downloader, or destructive migration is introduced.

### Reviewed feature-length MP4

The fixed source registry additionally includes Nina Paley's **Sita Sings the
Blues (2008)**, TMDB 20529. The creator's [official download page](https://www.sitasingstheblues.com/watch.html)
links the original at [Internet Archive](https://archive.org/details/Sita_Sings_the_Blues),
which reports CC0 for the work, a 1920×1080 H.264 MP4, 4,428,753,160 bytes and
4,891.24 seconds. The exact HTTPS archive storage URL returned HTTP 200 with
that content length and media type. The worker checks fixed file length,
content type and the archive-published SHA-1 before handing the completed
file to the existing verifier/importer. No arbitrary MP4 URL or source search
is accepted. Existing WebM identities and paths are unchanged.

Update `/usr/local/lib/screenroom_open.py` from the deployed site code and
restart `screenroom-open` only when no transfer is running. The existing
helper's disk reserve, file checks and antivirus limits remain unchanged;
if its optional antivirus refuses large files, the file remains held instead
of bypassing the scan. This new title is not offered by an older worker.
