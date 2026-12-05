# Modyukle — Minecraft mod uploader

Upload a Minecraft mod to all of these platforms with a single command (or a small GUI):

- **Modrinth**
- **CurseForge**
- **GitHub Releases**
- **Nexus Mods**

**New:** API keys are now stored in the system keyring (**KWallet** on KDE, GNOME Keyring, Windows Credential Manager, macOS Keychain) instead of shell variables — old fish variables are migrated automatically. See [Tokens](#tokens-once) and [Security](#security).

Built for MCreator workspaces, but works with any mod jar. It lives outside the mod's own project because MCreator overwrites `build.gradle`; uploading is done by a standalone Gradle project using [mod-publish-plugin](https://modmuss50.github.io/mod-publish-plugin/) 2.2.1.

## Repository layout
- `yukleyici/` — the tool itself ("yükleyici" = uploader): `modyukle.py` (CLI), `modyukle_gui.py` (PyQt6 GUI, English/Turkish), `nexus_bbcode.py` (Markdown → BBCode for Nexus pages) and the Gradle upload engine.
- `yukleyici/modlar/<mod>/` — per-mod settings (`ayarlar.properties` = settings) and `changelog.txt`.
- `aciklamalar/` — page descriptions per mod (`<mod>.txt`: first line = short summary, text after `---` = full page). Used when creating new Modrinth projects, GitHub READMEs and Nexus pages.
- `publishMods.gradle` — snippet for hand-written (non-MCreator) Gradle projects.
- `ileride-github-actions/publish.yml` — optional GitHub Actions workflow, currently unused.

## Usage
```
modyukle <platform> <project> <jar> [--prova] [--incele]

modyukle hepsi ardinyos_biomes ~/Downloads/ardinyos_biomes-2.0.2-neoforge-26.1.2.jar
modyukle modrinth,github new_mod ~/new_mod-1.0.0-neoforge-26.1.2.jar --prova
```
- **platform:** `modrinth`, `github`, `curseforge`, `nexus`, `hepsi` (= all) or a comma-separated list.
- **project:** project name (`ardinyos_biomes` → Modrinth slug / GitHub repo `ardinyos-biomes`).
- **jar:** the exported mod file. Name, version, Minecraft version and dependencies are read from the jar's `neoforge.mods.toml`.
- `--prova` (dry run): creates and uploads nothing, only shows what would happen. Running `modyukle` with no arguments prints help and the known projects.
- `--incele` (review): submit a draft Modrinth project for review without asking.
- Other flags: `--kaynak=<workspace>` (commit the mod source to the GitHub repo before the release), `--dosya-adi=<name.jar>` (upload under a different file name), `--etiket=<tag>` (GitHub tag, default `v<version>`).
- Other commands: `modyukle readme <project>` (write the GitHub README + repo description from `aciklamalar/<project>.txt`; also done automatically on every GitHub upload, hand-edited READMEs are left alone unless `--evet`), `modyukle sayfa <project>` (update the Nexus page description), `modyukle kaynak <project> <workspace>` (push source code to GitHub only).

**If the project doesn't exist yet**, it is created: a draft on Modrinth (asks for description/category/license) and a repo on GitHub.
**If it exists**, only the new version is uploaded; a platform where that version already exists is skipped.
**After a Modrinth upload**, the version's environment is set from `ayarlar.properties → ortam=` (default `client_and_server`; the plugin uses the v2 API, which would leave it `unknown`). Drafts can be submitted for review.
**CurseForge** projects can't be created through the API: create it on the site and enter the Project ID when asked.
**Nexus Mods** uses the official v3 upload API; you open the mod page on the site once and enter its address, the rest is stored in `ayarlar.properties`. Files over 100 MiB are not supported yet.

Project IDs are stored in `yukleyici/modlar/<project>/ayarlar.properties` (created on first run).

## GUI
`python3 yukleyici/modyukle_gui.py` — pick a game and a source (ready `.jar` or build from a workspace), choose platforms, edit changelog / settings / descriptions, and run (with dry-run option). Settings (⚙, Ctrl+,) hold the language (English default, Turkish available), API keys and GitHub login/logout.

## MCP server (AI agents)
`yukleyici/modyukle_mcp.py` is a stdio MCP server (standard library + the optional `keyring` package) so an AI agent can use Modyukle.

Tools: `status` (keys/GitHub login), `list_projects`, `get_project`, `jar_info`, `find_jars`, `set_changelog`, `set_description`, `set_setting`, `upload`, `update_github_readme`, `update_nexus_page`, `push_source`.

- Everything that touches a website is a **dry run unless `dry_run=false`** is passed.
- modyukle's questions (CurseForge ID, Nexus page address, "submit for review?") are answered from the `answers` list in order. If it runs out, the run stops cleanly and returns `pending_question`; call again with the answer appended.
- Keys come from the same store as the CLI/GUI. Key values never appear in tool results (they are masked as `***`); the agent never needs to see a key.

Hermes: `hermes mcp add modyukle --command /usr/bin/python3 --args /path/to/yukleyici/modyukle_mcp.py`, then `hermes config set mcp_servers.modyukle.timeout 1800` (uploads can take longer than the default 300 s).
Other clients (Claude Desktop, etc.):
```json
{"mcpServers": {"modyukle": {"command": "/usr/bin/python3", "args": ["/path/to/yukleyici/modyukle_mcp.py"]}}}
```

## Tokens (once)
| Variable | Where to get it | Permissions |
|---|---|---|
| `CURSEFORGE_TOKEN` | curseforge.com → Account → API Tokens | – |
| `MODRINTH_TOKEN` | modrinth.com → Settings → PATs | Create projects, Create versions, Write projects |
| `NEXUS_TOKEN` | Nexus Mods → API access | – |
| GitHub | `gh auth login` is enough | – |

Enter them in the GUI (**Settings → API keys**) or in a terminal with `modyukle anahtar MODRINTH_TOKEN` (the key is typed hidden, never on the command line). `modyukle anahtar` shows which keys are set (masked) and where they are kept.

Keys are stored in the system keyring (KWallet or GNOME Keyring) through the Python [`keyring`](https://pypi.org/project/keyring/) package (`pip install keyring`, Arch: `python-keyring`). Without a keyring they go to an owner-only file (`~/.config/modyukle/keys.json`), which is **not encrypted** — the GUI warns about this. An environment variable with the same name overrides the stored key (CI). Keys saved by older versions as fish universal variables are moved into the keyring automatically and removed from fish.

## Security
Modyukle handles other people's API keys, so:
- Keys are never exported to the shell, never put on a command line (visible in `ps`) and never printed; GUI and MCP output masks every known key value (line by line, before anything is shortened).
- Keys are only sent to their own service: HTTP redirects do not carry them, and `NEXUS_API_BASE` (tests) accepts only a local server.
- modyukle does not put keys into its own environment. Gradle gets only the key of the platform it uploads to (a dry run gets none); `gh`, `git`, `fish` and workspace builds run without any key.
- Gradle runs with a temporary, owner-only project cache (Gradle would otherwise keep the keys in plain text under `.gradle/`) and without a lingering daemon. The cache lives in `$XDG_RUNTIME_DIR/modyukle` (in memory, per user) and is deleted at the end, also when the run is stopped (SIGTERM, GUI Stop, closing the GUI); if modyukle is killed outright, Gradle stops with it and the next run removes the leftover cache.
- Source pushes go to **public** repos: the folder must be a mod workspace (`build.gradle` + `src/`, never the home folder), key/credential files (`.env`, `*.p12`, `*.jks`, SSH keys, …) are never pushed, and every file is scanned for saved keys and token patterns — one hit stops the whole run, dry runs included.
- Values in `ayarlar.properties` are format-checked before they reach `gh`, `git` or an API URL (answers to questions are checked immediately), and the file may only contain plain ASCII `key=value` lines so that Gradle (Java) reads exactly what Modyukle checked.
- Gradle wrapper and distribution are pinned by SHA-256, and the publishing plugin with its dependencies by `gradle/verification-metadata.xml` (regenerate it with `./gradlew --write-verification-metadata sha256 help -Pmod=ornek -Pjar=x -Pad=x -Psurum=1 -Pmc=1 -Pyukleyici_turu=neoforge` after changing the plugin version).

## For every release
1. Bump the version in MCreator (Workspace settings; `1.0.1-alpha`, `-beta` for pre-releases).
2. MCreator → **File → Export mod**.
3. Write the changes into `yukleyici/modlar/<project>/changelog.txt` (archived as `changelog-<version>.txt` after upload).
4. `modyukle hepsi <project> <jar>`

> The same version can't be uploaded twice (the sites reject it) — bump it in MCreator first.
> Without "Read user data" on the Modrinth PAT some test calls return a misleading 401; uploading doesn't need it.
> Note: CLI flags and the folder names (`yukleyici`, `modlar`, `aciklamalar`) are Turkish for historical reasons; messages and the GUI are bilingual.
