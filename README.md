# US HTS + Mexico DOF feeds

Public mirrors consumed by `clahor-platform`'s `data_watch`.

## US HTS

Daily mirror of the current USITC Harmonized Tariff Schedule release.

- `main` branch: `latest.json` (heartbeat + current release metadata and file
  hashes) and the fetch workflow.
- `data` branch: single-commit force-pushed branch carrying the latest
  `hts-export.json`, `ch99.pdf` and `meta.json` (only rewritten when the
  USITC release name changes).

The data is published by the U.S. International Trade Commission and is in the
public domain.  No credentials are stored in this repository.

## Mexico DOF

Daily mirror of Mexico's *Diario Oficial de la Federación* foreign-trade
notices, fetched through the official SIDOF JSON API
(`sidof.segob.gob.mx/dof/sidof`) which is reachable from GitHub runners where
`dof.gob.mx` is not.

- `dof/latest.json`: heartbeat + notice metadata for the last 14 days.
- `dof/notices/<codNota>.json`: full plain text of each kept notice.
- `.github/workflows/dof-fetch.yml`: 04:15 and 14:15 UTC daily, plus pushes.

Details in [`dof/README.md`](dof/README.md).
