# Read an immutable public results edition

Run `pm861 public-results DATASET VERSION MANIFEST_SHA256` to read the verified center manifest. Add `--path MEMBER` to stream an exact member after checking its receipt, digest and byte count. The ordinary project account uses the existing public reader and keeps the consumer's first verified read time in its history index. Source clocks with unknown values remain null. An optional `--as-of UTC` checks the release time and, for a selected member, its origin, center and consumer clocks.

For the December J1 release, the current member contains the 167 completed matches through 2026-11-29. The 2025 member contains 244 additions to the 136 results in the previously published OpenFootball score file. The centennial competition has its own member. These editions can be read directly on a machine with the registered public route.

```sh
pm861 public-results peer-results-refresh-j1 delta-20261203-298b8d883d10 f1c7900ce483a11349808b19669f21e3a47f0738eae26b97c5dbb9291c7fc6dd --path football/j1/2026-27/verified-scores.json
```
