# ephios-documents

A standalone, pure-stock [ephios](https://ephios.de) plugin for attaching and managing files on events, shifts, and any extensible model declaring a Django `GenericRelation` to `documents.DocumentLink`.

## Features

- **Document Library Views:** Upload, edit, download, and delete files at `/files/` (mounted separately from stock `ephios.plugins.files`'s `/documents/` routes to avoid URL collisions), with upload size limits (30 MiB) and quota enforcement via stock `settings.GET_USERCONTENT_QUOTA()`.
- **Stock Event & Shift Attachment Workflow:** Mirrors stock `ephios.plugins.files` — planners select and attach viewable uploaded files on event and shift forms via `Select2MultipleWidget` (with a direct link to `/files/create/` in the field help text when permitted to upload new files).
- **Target-Driven Access Control:** Visibility and edit permissions follow the attached target record (`core.view_event` / `core.change_event` for events and shifts, or `viewable_by(user)` / `may_change(user)` for custom carrying models).
- **Shared Files & Safe Cleanup:** Copying a shift links the copy to the same stored file without duplicating storage; detaching removes only the link while keeping the file in the library, and deleting an unlinked document removes the underlying stored file on transaction commit.
- **Audit Logging:** Integrates with `ephios.modellogging` for `Document` changes and provides `DocumentLinkLogRecorder` for models that want attachment history logged alongside their own changes.
- **Extensible Generic Links:** Any other plugin model can carry files by adding a `GenericRelation("documents.DocumentLink", ...)` and implementing `viewable_by(user)` on its manager and `may_change(user)` on its model.

## Compatibility

- Pure stock `ephios >= 0.27.1` (no edits to `ephios.settings`, `INSTALLED_APPS`, `MIDDLEWARE`, or `ephios.urls` required)
- Python `>= 3.11`

## Installation

Install the package into your ephios environment:

```bash
pip install ephios-documents
```

Run database migrations:

```bash
python -m ephios migrate
```

Then enable **Documents** in ephios under **Management → Settings → Plugins**.

> **Note:** Stock ephios ships a built-in `ephios.plugins.files` plugin under `/documents/`. `ephios-documents` mounts its views under `/files/` (URL namespace `documents`) so both plugins can coexist without URL conflicts. You can disable the built-in `Files` plugin in ephios plugin settings if you only want `Documents`.

## Configuration

- **Storage quota:** Uses stock ephios's `settings.GET_USERCONTENT_QUOTA()` (controlled by `MEDIA_FILES_DISK_QUOTA` in the ephios environment).
- **Permissions:** Assign the **Can change files** group permission (granting `documents.add_document`, `documents.change_document`, and `documents.delete_document`) via ephios group settings.

## Development & Testing

```bash
pytest
```
