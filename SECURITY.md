# Security policy (fork Eidnes/opencarwings)

This fork adds one thing to OpenCARWINGS: the LeafSpy upload app in
[`leafspy/`](leafspy/README.md) on the `leafspy-upload` branch, plus the
fork-only image workflow `.github/workflows/fork-image.yml`. It is a proof of
concept, maintained on a best-effort basis.

## Reporting a vulnerability

- **In the `leafspy` app or the fork's workflow:** please report it
  privately via GitHub: *Security* tab > *Report a vulnerability* on
  <https://github.com/Eidnes/opencarwings>. Please don't open a public issue
  or discussion for it.
- **In OpenCARWINGS itself** (everything outside `leafspy/` and the fork
  workflow): report it to the upstream project,
  <https://github.com/developerfromjokela/opencarwings>, not here.

Please include what is affected, how to reproduce it, and the impact you
see. You will get an answer as soon as possible; there is no fixed response
time.

## Supported versions

Only the latest commit on `leafspy-upload` and the image
`ghcr.io/eidnes/opencarwings:leafspy-upload` built from it.
