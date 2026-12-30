# Mexico DOF feed (SIDOF mirror)

Daily mirror of Mexico's *Diario Oficial de la Federación* (DOF) notices that
touch foreign trade, consumed by `clahor-platform`'s `data_watch`
(`mx_dof_regulatory`).

- Source: the official SIDOF JSON API (`https://sidof.segob.gob.mx/dof/sidof`),
  run by the Secretaría de Gobernación. `dof.gob.mx` itself returns HTTP 504 to
  GitHub's US-hosted runners and cannot be resolved from the production server
  in China; SIDOF carries the same notes and answers the runner.
- Kept notices: non-aviso notes from SE, SHCP, SAT and ANAM, plus any note
  whose title matches trade terms (arancel, importación, aduan..., etc.).
- Files: `latest.json` is the feed (heartbeat, last 14 days of notice metadata);
  `notices/<codNota>.json` holds each notice's plain text (capped at 300,000
  characters, `truncated` flag when cut).
- Schedule: 04:15 and 14:15 UTC (22:15 and 08:15 Mexico City), after the
  vespertina / matutina editions. The workflow also runs on pushes to `main`.
- This repository is public and holds only public DOF data. No credentials and
  no AI here; the server's `data_watch` downloads the feed, runs the LLM
  triage, and records the results in its own database.
