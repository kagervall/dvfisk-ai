# Windows: use WSL2

Native Windows is **not supported yet**. The repository assumes a POSIX
environment:

- the CLI and MCP launchers are bash scripts;
- the core modules use `fcntl` for hydration locks, which is not available in
  Windows Python;
- the documented virtualenv paths are `.venv/bin/...`;
- MCP registration uses `bash` and symlinks.

Git Bash alone is **not** enough: it provides a shell, but Python still runs
as Windows Python and fails on `import fcntl`.

Use **WSL2 with Ubuntu** and follow the normal Linux instructions. This is the
tested Windows route.

## 1. Install WSL2

In PowerShell as Administrator:

```powershell
wsl --install -d Ubuntu
```

Reboot if prompted, then open **Ubuntu** from the Start menu and create your
Linux user. Check that version 2 is in use:

```powershell
wsl --list --verbose
```

## 2. Install prerequisites inside Ubuntu

```bash
sudo apt update
sudo apt upgrade -y
sudo apt install -y python3 python3-venv git sqlite3
```

If you use SSH with GitHub, make sure your key is available inside WSL; or
clone with HTTPS.

## 3. Clone into the WSL filesystem

Keep the repository in your Linux home, for example `~/Projects/dvfisk-ai`.
Do **not** work from `/mnt/c/...` unless you have to: SQLite, file locks, shell
scripts, and many small files are slower and less reliable across the Windows
filesystem boundary.

```bash
mkdir -p ~/Projects
cd ~/Projects
git clone git@github.com:kagervall/dvfisk-ai.git
cd dvfisk-ai
```

HTTPS alternative:

```bash
git clone https://github.com/kagervall/dvfisk-ai.git
```

## 4. Create the virtualenv

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
source .venv/bin/activate
```

Keep the virtualenv active for step 5: the fetch and build commands import
`requests`, which the pip step above installs into `.venv`.

Verify the dependency that native Windows lacks:

```bash
.venv/bin/python -c "import fcntl; print('fcntl OK')"
```

## 5. Fetch and build the datasets

```bash
python3 -m datasets.sers.fetch_sers
python3 -m datasets.sers.build_db

python3 -m datasets.nors.fetch_nors
python3 -m datasets.nors.build_db

python3 -m datasets.kul.fetch_kul
python3 -m datasets.kul.build_db
```

The NORS fetch also crawls the municipality mapping and can take about a
minute. The KUL catalog crawl takes about ten seconds.

Verify all three indexes using the repository launcher:

```bash
./bin/dvfisk sers info
./bin/dvfisk nors info
./bin/dvfisk kul info
```

After step 6 installs the launchers on `PATH`, the shorter `dvfisk ...` form
works from anywhere.

## 6. Install the launchers

```bash
mkdir -p ~/.local/bin
ln -sfn "$PWD/bin/dvfisk" ~/.local/bin/dvfisk
ln -sfn "$PWD/bin/dvfisk-mcp" ~/.local/bin/dvfisk-mcp
```

Add `~/.local/bin` to `PATH` if it is not already:

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc
source ~/.bashrc
command -v dvfisk-mcp
```

## 7. Register the MCP servers

### Recommended: run the agent inside WSL2

If OpenCode, Hermes, or another MCP client runs inside WSL2, use the normal
Linux registration:

```bash
opencode mcp add sers --global -- dvfisk-mcp sers
opencode mcp add nors --global -- dvfisk-mcp nors
opencode mcp add kul  --global -- dvfisk-mcp kul
opencode mcp list
```

Hermes configuration is the same as in the dataset guides:

```yaml
mcp_servers:
  sers:
    command: "dvfisk-mcp"
    args: ["sers"]
    timeout: 120
    supports_parallel_tool_calls: true
```

### Alternative: agent runs on Windows, server runs in WSL2

If the agent runs on the Windows host, have it start the MCP server through
`wsl.exe`. For OpenCode:

```jsonc
{
  "mcp": {
    "servers": {
      "sers": {
        "type": "local",
        "command": [
          "wsl.exe",
          "-d",
          "Ubuntu",
          "--",
          "bash",
          "-lc",
          "cd ~/Projects/dvfisk-ai && ./bin/dvfisk-mcp sers"
        ]
      }
    }
  }
}
```

Use the same pattern for `nors` and `kul`. The `bash -lc` form loads your WSL
profile and `PATH`. Adjust the distribution name and repository path to match
your installation.

If Hermes runs on Windows, use the equivalent `command`/`args`:

```yaml
mcp_servers:
  sers:
    command: "wsl.exe"
    args:
      - "-d"
      - "Ubuntu"
      - "--"
      - "bash"
      - "-lc"
      - "cd ~/Projects/dvfisk-ai && ./bin/dvfisk-mcp sers"
```

### Skills on the Windows host

If the agent runs on Windows, point its skill directory at the WSL path
instead of copying the skill:

```text
\\wsl.localhost\Ubuntu\home\<user>\Projects\dvfisk-ai\skills
```

The exact UNC path depends on your WSL distribution name and Linux username.
Running the agent inside WSL avoids this path translation.

## 8. Keep the database on the Linux filesystem

SQLite WAL files, rebuilds, and hydration locks behave best on the WSL ext4
filesystem. If the repository lives under `/mnt/c`, a rebuild can be slow or
fail while another Windows process has the database open. Move the checkout
into `~/Projects/...` if you see file-lock or permission errors.

## Dataset guides

- [SERS agent guide](sers/agents.md)
- [NORS agent guide](nors/agents.md)
- [KUL agent guide](kul/agents.md)

## What would be needed for native Windows support

Native support is a code change, not just a documentation change:

- replace `fcntl` with a cross-platform lock (`filelock` or an `msvcrt`
  fallback);
- add `.cmd` or Python launchers for `dvfisk` and `dvfisk-mcp`;
- update MCP configs to launch Windows Python directly;
- update all install and run examples for PowerShell/cmd;
- test hydration concurrency and WAL rebuilds on Windows.

Until then, WSL2 is the supported Windows environment.
