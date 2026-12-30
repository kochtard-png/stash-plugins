# Stash Plugins

A collection of Stash plugins for media library maintenance.

## Install

Add this source in **Stash → Settings → Plugins → Available Plugins → Add Source**:

```text
https://kochtard-png.github.io/stash-plugins/main/index.yml
```

Choose a local path such as `kochtard-plugins`, refresh, and install the plugin you want.

| Plugin | Description |
| --- | --- |
| [Media Integrity Checker](plugins/mediaIntegrity/README.md) | Read-only, resumable disk readability and media decode checks for video, image, and other files. Optional in-app review tags. |

The repository is built from the official Stash plugins repository template. GitHub Actions packages plugins and generates the source index. Reports and media remain on the user's server.

## Tests

With Python 3 and FFmpeg/FFprobe installed:

```sh
python3 -m unittest discover -s tests -v
```

The tests use generated files and a mocked local Stash API.

## Licence

AGPL-3.0 (see [LICENCE](LICENCE)).
