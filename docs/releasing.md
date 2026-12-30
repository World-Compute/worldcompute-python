# Publishing World Compute

Use PyPI trusted publishing; do not store a permanent PyPI token in GitHub.
The author and maintainer are World Compute (team@worldcompute.org).

## Publisher configuration

The `worldcompute` PyPI project already exists. Sign into its owner account,
open the project's [Publishing settings](https://pypi.org/manage/project/worldcompute/settings/publishing/),
and add or verify a GitHub Actions trusted publisher with:

| Field | Value |
|---|---|
| PyPI project | `worldcompute` |
| GitHub owner | `World-Compute` |
| Repository | `worldcompute-python` |
| Workflow filename | `publish.yml` |
| Environment | `pypi` |

The release workflow uses the GitHub repository environment `pypi`; that name
must match the publisher. A pending publisher is only for creating a new PyPI
project, not for repairing this existing project's configuration. See
[adding a publisher to an existing project](https://docs.pypi.org/trusted-publishers/adding-a-publisher/).

## Release

The next candidate is `0.1.0a4`. It adds typed `Cell(robots=..., mode=...,
playground=True)` declarations, renewable simulation leases, and a session-bound
playground. `0.1.0a3` remains the current published package. Publication and live
qualification of the new flow are pending.

1. Qualify the matching broker, playground, host allocation, controls, and gateway
   deployment using the candidate wheel. Check fresh runtime allocation, confirmed
   simulated motion, viewer readiness, renewal, and release/interrupt cleanup.
   No physical hardware is part of this release qualification.
2. Select the exact qualified commit with green CI and check its `pyproject.toml`
   version. Normally this is a merged release PR; an explicitly authorized branch
   prerelease can use its exact commit while review continues. Publish the GitHub
   prerelease tagged `v0.1.0a4` from that commit. Do not merge a PR as an incidental
   publishing step or move an existing release tag.
3. The `publish.yml` workflow tests, builds and checks the distributions, installs
   the wheel into a clean environment, checks the typed `Cell` import and `py.typed`
   marker, then publishes using short-lived identity. The workflow runs only when
   the GitHub release is published; pushing a branch or tag alone does not publish.
4. Verify `python -m pip install worldcompute==0.1.0a4` in a new environment.
   Outside the source tree, check `worldcompute --version`, `worldcompute --help`,
   `worldcompute run --help`, and the retained `worldcompute-quickstart --help`.
   Compare the installed artifact's hash with PyPI metadata and check its provenance.
5. Run `python examples/leased_trajectory.py` with the installed package against
   the qualified session backend. Confirm the session playground opens and no
   trajectory command runs before its viewer is ready. Verify cached-login reuse,
   release, and interruption using the simulation only.
6. Update README and publication status only after upload succeeds. Upgrade the
   Mac trajectory playground to the exact published version and retain the old
   commands-only script separately.

Do not reuse a published version. For a defective release, yank it on PyPI and
publish a corrected version. Package publishing does not deploy the backend.

The GitHub repository moved from `worldcompute001` to `World-Compute`. A trusted
publisher registered for the old owner does not authorize the new owner: verify
the PyPI project's publisher matches the current owner, repository, workflow,
and environment. A failed publishing job is not a published release.

After fixing a publisher mismatch, rerun only the failed publishing job when
the same run's build passed and its distribution artifact is still available.
This reuses the tested wheel and source archive from the original release
commit. Verify whether either file reached PyPI before retrying; do not move
the release tag or rebuild different contents under an uploaded version.

## Qualification evidence

- Remote simulation: request `339982bb-c4f2-4fdb-af50-2046d1687c75`, completed,
  measured targets, session stopped/released.
- Attended SO100 reset: request `5bc65e51-2170-4105-871e-ed54726bc64a`, completed,
  all six joints within 0.5 degrees, session stopped/released.
- These runs used the source SDK. Release wheel installation and public-index
  installation are separate checks; neither implies all physical modes are tested.
- Release wheel `0.1.0a1`: installed with dependencies into a fresh virtualenv,
  outside the source checkout. Installed `worldcompute-quickstart` completed
  remote simulation request `8c047284-e223-4e2d-be99-1e85c4d103f5`, measured all
  six targets, then stopped/released. That check did not verify installation
  from public PyPI.
- Public PyPI `0.1.0a3`, 2026-12-30 UTC: the original release artifacts published
  successfully in [workflow attempt 2](https://github.com/World-Compute/worldcompute-python/actions/runs/52614614084/attempts/2).
  A fresh Python 3.11.14 environment on macOS arm64, outside the source tree,
  passed installation, `pip check`, version/help, both console entry points,
  and isolated imports.
  The installed wheel hash matched PyPI metadata; wheel and source provenance
  matched the configured publisher and release commit
  `596dbd69dcc6aa936728275cdd2a6e5ffbc23f26`. This check performed no live sign-in
  or runtime operations.
