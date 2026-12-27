# Twiggy Genie — Local Development Setup Guide

This guide walks through setting up and running the **Twiggy Genie** backend locally on Windows (PowerShell), including the development authentication bypass.

## Prerequisites

- **Python 3.12+** (recommended; Python 3.9 is incompatible with `mcp`)
  - Verify installed versions with:
    ```powershell
    py -0
    ```
  - If Python 3.12 is not installed, install it via `winget` (then close and reopen PowerShell):
    ```powershell
    winget install -e --id Python.Python.3.12
    ```
  - *(Note: If the MSI installer fails with exit code `1603`, uninstall any partial Python 3.12 entry under **Settings > Apps > Installed apps** and retry as Administrator, or use `uv`: `winget install -e --id astral-sh.uv` followed by `uv python install 3.12`.)*

---

## 1. Create the Virtual Environment (in `backend/`)

Keep `.venv` inside `backend/` so relative paths (such as `seed\restaurants.json`) and `app.main:app` imports resolve cleanly.

```powershell
cd C:\Users\Aadmin\Desktop\twiggy-genie\backend
py -3.12 -m venv .venv
```

*(Never move a `.venv` folder with `Move-Item` on Windows—launcher executables bake in absolute paths and will break. If you need to relocate it, delete and recreate it.)*

---

## 2. Install Dependencies

Upgrade `pip` and install the required packages. Pin **`mcp<2`** so `mcp.server.fastmcp` remains available (MCP 2.x renamed `FastMCP` to `MCPServer`).

```powershell
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install "mcp<2" fastapi "uvicorn[standard]"

if (Test-Path .\requirements.txt) {
  .\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
}
```

Quick verification:
```powershell
.\.venv\Scripts\python.exe -c "import mcp.server.fastmcp, fastapi, uvicorn; print('ok')"
```

---

## 3. Run the Backend (with Auth Bypass)

From `twiggy-genie\backend`, enable `TWIGGY_AUTH_BYPASS` and launch `uvicorn` on port `8002`:

```powershell
$env:TWIGGY_AUTH_BYPASS = "1"
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8002 --reload
```

You can also activate the virtual environment first if you prefer shorter commands:
```powershell
.\.venv\Scripts\Activate.ps1
$env:TWIGGY_AUTH_BYPASS = "1"
uvicorn app.main:app --host 127.0.0.1 --port 8002 --reload
```

---

## 4. Verify the Server & Auth Bypass

In a second PowerShell window, run a quick smoke test against the login endpoint:

```powershell
$body = @{ email = "admin@twiggy.com"; password = "admintest" } | ConvertTo-Json
Invoke-RestMethod -Uri "http://127.0.0.1:8002/api/auth/login" -Method Post -ContentType "application/json" -Body $body
```

You can also open `http://127.0.0.1:8002/docs` in your browser to inspect available endpoints.

---

## Troubleshooting

| Issue | Cause | Fix |
| :--- | :--- | :--- |
| `uvicorn : The term 'uvicorn' is not recognized` | `uvicorn` isn't on `PATH` or venv isn't activated | Run `.\.venv\Scripts\uvicorn.exe` or `.\.venv\Scripts\python.exe -m uvicorn`. |
| `No matching distribution found for mcp[cli]` | Active Python is `< 3.10` (e.g., 3.9) | Install Python 3.12 and recreate `.venv` with `py -3.12 -m venv .venv`. |
| `ModuleNotFoundError: No module named 'mcp.server.fastmcp'` | `mcp` 2.x was installed | Pin to 1.x: `.\.venv\Scripts\python.exe -m pip install "mcp<2"`. |
| `ModuleNotFoundError: No module named 'app'` | Launched from repo root instead of `backend/` | `cd backend` first, or pass `--app-dir backend` to `uvicorn`. |
| `FileNotFoundError: 'seed\restaurants.json'` | Working directory isn't `backend/` | Run `uvicorn` from inside `backend/` so relative seed paths resolve. |
| `Fatal error in launcher: Unable to create process...` | `.venv` folder was moved after creation | Delete `.venv` (`Remove-Item -Recurse -Force .\.venv`) and recreate it in `backend/`. |

---

## Notes

- **Git:** Make sure `.venv/` is listed in `.gitignore`.
- **Editor:** Point your IDE's Python interpreter to `backend\.venv\Scripts\python.exe`.
- **Dependencies:** Keep `mcp<2` pinned in `backend/requirements.txt` (or `pyproject.toml`) to prevent accidental upgrades to 2.x.