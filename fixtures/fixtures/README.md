# Fixtures

One folder per client (`acme`, `globex`, `initech`). Each has its own Google Ads customer ID and GA4 property
(see `meta.json`). Dates: 2026-10-12 to 2026-12-06 (inclusive). Weeks run Mon-Sun.

| file | grain | notes |
|---|---|---|
| `ads_campaign_daily.json` | campaign x device x day | `cost` in account currency (not micros); impression-share fields are null for non-Search |
| `ads_keyword_daily.json` | keyword x device x day | Search campaigns only |
| `ads_change_history.json` | one row per change event | `timestamp_utc`, old/new values |
| `ga4_source_medium.json` | session source/medium x day | `key_event_conversions` = GA4 key events |
| `ga4_landing_page.json` | source/medium x landing page x day | sums to the source/medium file |

Every row has a stable ID (`row_id` or `change_event_id`). GA4 and Google Ads are separate systems and do not
have to agree. The GA4 files include non-Google-Ads sources (organic, direct, email, paid social, Bing).
