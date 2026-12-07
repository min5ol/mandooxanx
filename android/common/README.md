# MDX Common Dispatcher ALPHA.001

Development branch only. Not a stable release. Base: 924c1b5f6dff9b6500d8a2fe83bf4980a3db5565.

- Existing YouTube modules, dependencies, version and runtime paths are unchanged. The original opener is preserved byte-for-byte under mdx_studio/common/v1/youtube-release-opener.
- The proposed YouTube installer page stages the original opener, verifies all embedded hashes and replaces only the shared opener. An existing identical dispatcher is preserved. Unknown newer/other MDX dispatchers are rejected; custom opener backup rules remain conservative.
- Existing --mdx-direct and exact YouTube install marker continue to work. Instagram and TikTok install markers are fixed to v100 for this alpha. Their future installers and active entrypoints are fixed paths under mdx_studio/mdx_installers and mdx_studio/products, respectively, with sibling .sha256 files. These products are NOT included.
- Future product installers must stage their own entrypoints, preserve old working entries on failure, share the install lock, and avoid changing YouTube's dependencies. Hashes provide integrity, not publisher authentication.
- Known limitations: Android Chrome SAF transaction behavior, cached legacy installer pages, interrupted mkdir lock recovery, dependency install concurrency across legacy share launches, clean-device setup and S23 Ultra regression tests remain release blockers. Never remove an install lock while an installer is alive.
- Do not merge or deploy until device checks and migration hardening are complete.

## ALPHA.002

User device report: YouTube works; Instagram/TikTok share sessions close without visible feedback. ALPHA.001 only printed messages before exit. ALPHA.002 adds bounded native notification and sheet, then toast fallback, for missing products and dispatcher errors. Native API availability and visible presentation remain to be tested on device. Installer recognizes ALPHA.001 hash for upgrade. No routing or media engine changes.
