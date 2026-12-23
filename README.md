# OcbNexusRelease7D2D

Reusable GitHub Action to publish an existing GitHub release archive to Nexus
Mods. It runs separately from the build: the compiler creates a draft release;
manually publishing that draft triggers this action.

## Setup

1. Create a Nexus Mods API key authorized to manage the mod and add it as the
   GitHub Actions secret `NEXUSMODS_API_KEY`. Never commit or share the key.
2. Find the Nexus **global mod ID** and **file group ID** for the existing
   file to update. These differ from the mod and file-version numbers in Nexus
   page URLs. Resolve a mod page with
   `https://api.nexusmods.com/v3/games/7daystodie/mods/<page-id>`; its `data.id`
   is the global mod ID. Confirm the file group ID in Nexus file management or
   the v3 API. The action verifies that the file belongs to the selected mod.
3. Add a separate release job to the mod's `.github/workflows/ci.yml`. Keep the
   current build job restricted to push events. Insert the verified numeric IDs
   and, if its description follows the format below, the target game version:

```yaml
on:
  push:
    # Keep the repository's existing branch and tag filters here.
  release:
    types: [published]

jobs:
  compile:
    if: github.event_name == 'push'
    # Keep the existing build configuration here.

  nexus-release:
    if: github.event_name == 'release' && !github.event.release.prerelease
    runs-on: ubuntu-latest
    permissions:
      contents: read
    concurrency:
      group: nexus-release
      cancel-in-progress: false
    steps:
      - name: Publish to Nexus Mods
        uses: OCB7D2D/OcbNexusRelease7D2D@master
        with:
          github_token: ${{ secrets.GITHUB_TOKEN }}
          api_key: ${{ secrets.NEXUSMODS_API_KEY }}
          mod_id: 'GLOBAL_MOD_ID'
          file_id: 'FILE_GROUP_ID'
          game_version: 'V3.4'
```

Publish the action repository and install the workflow before tagging the
release. The example uses `master` to match the existing compiler action;
for immutable deployments, pin it to a reviewed commit SHA instead. A release
published by a workflow using `GITHUB_TOKEN` may not trigger a second workflow;
manual publication of the draft does trigger the `published` event.

## Requirements and behavior

- The runner needs Python 3.11 or newer and the GitHub CLI (`gh`); the example
  uses GitHub's Ubuntu runner. `GITHUB_TOKEN` must be able to read the release.
- The tag must be `X.Y.Z` and match the tagged `ModInfo.xml` version. The
  tagged README must contain exactly one nonempty `### Version X.Y.Z` section.
- The release must have exactly one uploaded `<Name>-<version>.zip` or
  `<Name>-<version>-<suffix>.zip` asset. The zip must contain
  `<Name>/ModInfo.xml` and `<Name>/README.md` matching the tag and changelog.
  The action checks the asset size, SHA-256 digest when provided, and zip CRCs.
- The action checks that the Nexus file belongs to the configured mod and that
  neither this file version nor this version's changelog already exists. It
  uses the official Nexus upload action, creates a main file version, leaves
  the previous version unarchived, updates the mod version, adds the README
  changelog and verifies the returned Nexus metadata. Prereleases are excluded
  in the example.
- The action reads the latest main file's description via Nexus GraphQL. With
  `game_version`, it replaces exactly one `This version is for 7D2D ...` line
  and records the previous compatibility and mod version. If the game version
  has not changed, it leaves the line unchanged. Without `game_version`, it
  preserves the description. Review compatibility before each release; update
  `game_version` along with the compiler's game version.
- For a different description format, omit `game_version` and optionally pass a
  complete `description` override. The inputs cannot be combined. Unsupported
  HTML, an ambiguous compatibility line or a description over 255 characters
  causes the job to stop before upload; edit the Nexus description or provide
  a reviewed override. Nexus file descriptions must be publicly readable.
- The underlying Nexus action and some Nexus endpoints are experimental or
  beta. Do not enable step-debug logging for jobs handling the Nexus key.

## Failure recovery

The file version is created before the changelog is added. A timeout or failed
run can therefore leave a partial publication. Inspect the Nexus file versions,
mod version and changelog before taking action; fix only the missing part.
Do not blindly rerun an upload, append the same changelog twice, delete files,
or move a tag. Reruns intentionally stop if the version or changelog exists.

See the [Nexus upload action](https://github.com/Nexus-Mods/upload-action)
and [Nexus API documentation](https://api-docs.nexusmods.com/).
