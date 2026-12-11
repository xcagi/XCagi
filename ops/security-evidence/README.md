# Controlled scanner originals

The daily scanner keeps native JSON/SARIF and tool logs in its private temporary directory. `private_scan_archive.py` bundles their exact bytes with the original repository, source commit, run ID and attempt. It sends the bundle to the existing rest-server over a pinned SSH tunnel and reads it back with restic before saving a separate encrypted receipt. Public artifacts continue to contain only the two aggregate count files. Archive IDs, native filenames, receipt metadata and subprocess diagnostics are not printed by the helper.

The private repository stores a `kind:bundle` snapshot and a `kind:receipt` snapshot. Both carry the same `gha-repository`, `gha-run`, `gha-attempt` and `gha-source` tags. A single comma-separated restic tag filter requires all tags. The receipt binds the original bundle digest and byte count to its full snapshot ID. If acknowledgement is lost after the bundle is stored, the next call verifies that original bundle before completing its receipt. An existing matching receipt is read back without creating a second identity. Conflicting bytes or multiple matching snapshots require reconciliation.

## Access and retention

The dedicated `security-evidence-main` GitHub environment permits only the `main` branch. Its four environment secrets are scoped to the archive step: `XCAGI_EVIDENCE_SSH_KEY`, `XCAGI_EVIDENCE_KNOWN_HOSTS`, `XCAGI_EVIDENCE_REST_PASSWORD` and `XCAGI_EVIDENCE_REPOSITORY_PASSWORD`. Scanner subprocesses do not inherit them. This is the authorised automated archive and readback identity; human audit access uses the existing protected operator session and root-owned configuration. Neither the repository password nor private SSH key belongs in source, tickets, public artifacts or logs.

The SSH identity has no shell sessions, reverse forwarding, agent forwarding or other port targets. It can forward only to the loopback rest-server. The independent server runs as `xcagi-evidence-store` with `--append-only --private-repos`, an owner-only repository and no public listener. HTTP authentication and repository encryption are separate. The transport identity cannot delete or overwrite snapshots through the server.

The operator policy is indefinite retention, minimum 120 days, without automatic `forget` or `prune`. The receipt records the authenticated HTTP server clock after the verified upload and a minimum retention date 120 days later. It does not trust the client-selected snapshot timestamp or schedule deletion. `expires_at: null` means the current policy has no expiry. Administrative retention changes require the controlled operator and must preserve the recorded minimum window. Public Actions retention remains 90 days and is not the retention authority for originals.

Auditors locate the receipt using all four original run tags plus `kind:receipt`, read `archive-receipt.json` with restic, and retrieve its `security-evidence.tar.gz` snapshot. Verify its digest and size before reading `bundle-manifest.json`; verify each native member against that manifest. Keep this output in the controlled audit session. A successful public count upload does not prove that this archive exists.

## Pinned components

| Component | Version | Licence | Approved Linux archive SHA256 |
| --- | --- | --- | --- |
| [restic](https://github.com/restic/restic/releases/tag/v0.20.0) | 0.20.0 | BSD-2-Clause | `0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7` |
| [rest-server](https://github.com/restic/rest-server/releases/tag/v0.15.0) | 0.15.0 | BSD-2-Clause | `822e3d7211077305ec358a8c6548ef46307ae53f71bc6a4a6da72ac53e35e007` |

The client also checks the extracted Linux restic binary digest before execution. SSH, authenticated REST, encryption, append-only storage and backup formats use these maintained components. The small Python adapter handles original build identity, byte verification and public/private output boundaries; it adds no business runtime or scanner-result ledger.

The receiving service, tunnel identity and environment controls have separate operational acceptance records. Repository tests use synthetic data and are not evidence that a real daily scan has reached the archive. Keep #407 open until the original workflow has run from its reviewed main commit, controlled-side original bytes and access/retention receipts have been checked, and public outputs have been inspected.

## Maven metadata for complete Java scans

The daily scanner restores the same Java 17 Maven cache and payment POM key as
the existing payment build. A cold cache is populated with the Apache Maven
Dependency Plugin 3.11.0 (Apache-2.0), using its pinned `resolve` goal. Its
diagnostics join the restricted native report directory. Only public dependency
artifacts in `~/.m2/repository` use Actions caching; native scanner output does not.
A failed warmup never substitutes for a successful complete Trivy report.

Trivy 0.76.1 retains remote dependency resolution and the original scanner gate;
`--offline-scan` is deliberately absent because uncached transitive dependencies
would otherwise be omitted. See the [upstream Maven 429 guidance](https://github.com/aquasecurity/trivy/blob/main/docs/guide/references/troubleshooting.md)
and the [pinned goal documentation](https://maven.apache.org/plugins/maven-dependency-plugin/resolve-mojo.html).
The cache fix requires a fresh main scan before scanner acceptance is claimed.
