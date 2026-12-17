# US HTS feed

Daily mirror of the current USITC Harmonized Tariff Schedule release.

- `main` branch: `latest.json` (heartbeat + current release metadata and file
  hashes) and the fetch workflow.
- `data` branch: single-commit force-pushed branch carrying the latest
  `hts-export.json`, `ch99.pdf` and `meta.json` (only rewritten when the
  USITC release name changes).

The data is published by the U.S. International Trade Commission and is in the
public domain.  No credentials are stored in this repository.
