# FonBet research v6: provider-authorized feed only

The production server no longer attempts website configuration discovery or rotates alternative website hosts. Two observed Render requests to the website configuration returned HTTP 200 / text/html (2161 bytes) rather than JSON; a user's browser exported valid JSON. This establishes materially different responses, not the cause (provider/CDN policy, WAF, routing, maintenance, etc.). No explicit machine-access agreement was established. Do not retry via alternative host, region, browser impersonation, proxy, cookies, or scraping service. Obtain provider confirmation first.

## Integration, after provider authorization

Configure Render secret/environment values only once the provider supplies an approved machine feed and explicitly permits its use from this service:
- `FONBET_APPROVED_FEED_URL`: provider-authorized HTTPS data endpoint, no query/credentials/fragment.
- `FONBET_APPROVAL_REFERENCE`: identifier of actual documented provider authorization (not a fabricated flag).
- Optional `FONBET_APPROVED_FEED_TOKEN`: provider-issued scoped read-only Bearer token; store in Render secrets, not repository/logs/chat.
- Optional `FONBET_APPROVED_EVENT_URL`: separately authorized full event-view endpoint on the same origin. If absent, event-view tools report unavailable rather than misrepresenting line as a complete event view.
- `FONBET_APPROVED_MIN_INTERVAL` >=60 seconds; respect provider's slower limit.
- `FONBET_APPROVED_MAX_AGE` 60-900 seconds; must not be smaller than polling interval.

The integration expects GET JSON with the following explicit contract:
```json
{"as_of_utc":"2026-12-26T05:00:00Z","payload":{"packetVersion":123,"fromVersion":0,"events":[],"sports":[],"customFactors":[]}}
```
Example only; empty arrays are invalid. Timestamp must come from an authorized data source, not local receipt time. If provider's API uses a different schema, implement a provider-approved adapter after inspecting its documentation. No automatic discovery and no fabricated provider timestamp.

The line pull is demand-driven under a shared lock, reuses only a fresh verified snapshot, has a total deadline and bounded technical backoff; respects 429/503 Retry-After; HTML or access-related errors latch until explicit reconfiguration; no redirects, no alternate domains. Full packet, unique IDs, future prematch root and usable decimal odds are checked. `/health` is process liveness, `/line-health` and MCP `fonbet_line_status` are data readiness (503 when unconfigured, blocked or stale). Status check itself never initiates traffic. Free Render may sleep/restart; do not claim continuously scheduled polling or durable storage. The actual live provider endpoint remains unconfigured pending authorization.

Unit/integration tests: `PYTHONPATH=src python -m unittest discover -s tests -p test_approved_feed.py -v`. Tests use MockTransport, not the external provider.

## Frozen-model research

The `research_v6/` scripts use only the exactly hash-verified original model bundle obtained separately by the owner; never load untrusted pickles. `predict.py` is byte-identical to frozen archive; model math/weight unchanged. `prepare_snapshot.py` cross-checks the user's CSV against original raw JSON, verifies event identities and ordinary root 1X2 odds, excludes unsupported markets and unresolved aliases, and supplies explicit source metadata. `prospective.py` enforces pre-start recording, exact model bytes, chronological receipt window, no duplicate event IDs; compares normalized market and model scores only on identical matched results. User-supplied snapshot without provider timestamp is an observed-receipt cohort, not a proven live feed. Do not mix it with source-timestamp-verified future cohorts. Store actual raw input, prepared rows, forecast ledger, official result URLs and independent tip digest privately; no market snapshots or trained model blobs are committed here. No actual wagers.
