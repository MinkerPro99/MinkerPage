Renew Certificate command: sudo sh -c 'systemctl stop nginx && certbot renew --force-renewal && cat /etc/letsencrypt/live/minkerpage.ch/privkey.pem /etc/letsencrypt/live/minkerpage.ch/fullchain.pem > /opt/psa/var/certificates/scf8o0f5undfqvj1wFzw8e && systemctl start nginx'
Manual pull: sudo plesk ext git --deploy -domain minkerpage.ch -name "MinkerPage.git"
Refresh after pull: sudo touch /var/www/vhosts/minkerpage.ch/httpdocs/tmp/restart.txt

## Email verification setup

Account email verification and password reset emails use Resend by default.
Create a Resend API key, then provide these environment variables to the Python backend before restarting it. The backend loads real `.env*` files from the same directory as `local_calendar_api.py`, in filename order. Template files ending in `.example`, `.sample`, or `.template` are ignored:

```env
EMAIL_PROVIDER=resend
RESEND_API_KEY=replace_with_resend_api_key
EMAIL_FROM=MinkerPage <onboarding@resend.dev>
```

For production, verify your own sending domain in Resend and replace `EMAIL_FROM` with something like `MinkerPage <no-reply@minkerpage.ch>`.
SMTP is still available as a fallback by setting `EMAIL_PROVIDER=smtp` and configuring `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, and `SMTP_USE_TLS`.

### Swiss Vault season highs

The Season High checkbox uses `GET /api/swiss-vault/season-high?season=s12`.
It shows the highest observed Rank Score and the best observed placement
separately. Seasons 9 and 12 have verified community-chart backfill; a final-only
archived observation is tagged `archive_final`, not presented as a peak.

Live-season requests to the endpoint capture the three verified Embark IDs via
the existing top-10,000 API, at most once every five minutes across workers.
The web lineup makes a nonblocking request during normal use; sampling pauses
when nobody requests the endpoint. Missing/gapped observations are not inferred.
`SWISS_VAULT_LIVE_SEASON` defaults to `s12` and should be updated at the next
season rollover. Keep `SWISS_VAULT_RANK_DB` on persistent writable local storage
outside the web root; by default it lives under the API user's home directory at
`.local/share/swiss-vault/season-high.sqlite3`. If storage is unavailable, the
endpoint still returns versioned seeds.
