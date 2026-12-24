# BatchOCR macOS 4.0.0

Run these commands on macOS from `BatchOCR_mac`:

```bash
./build.sh
```

The build installs `requirements.txt` in a local virtual environment, builds the
shared frontend and packages one application with OS Native, Tesseract,
RapidOCR and Docling support. `all` and the compatibility alias `standard`
both build the same v4 application.

Outputs:

- `dist/BatchOCR.app`
- `installer_output/BatchOCR_v4_0_0_mac_<arch>.pkg`
- `installer_output/BatchOCR_v4_0_0_mac_<arch>.dmg`

The PKG offers optional Tesseract installation, language data and Docling model
downloads. The DMG includes the Tesseract helper scripts. User data is stored
in `~/Library/Application Support/BatchOCR`.
Docling downloads run as the logged-in desktop user and require an active user
session, so the models are cached in that user's account.

Set `DEVELOPER_ID_APPLICATION` and `DEVELOPER_ID_INSTALLER` for signed builds.
Notarization also uses `APPLE_ID`, `APPLE_TEAM_ID` and
`APPLE_APP_SPECIFIC_PASSWORD` when configured. Native bundle and installer
validation requires macOS.
