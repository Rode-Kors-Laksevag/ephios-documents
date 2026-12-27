# ephios-documents

A standalone, pure-stock [ephios](https://ephios.de) plugin for attaching and managing files on events, shifts, and any extensible model declaring a Django `GenericRelation` to `documents.DocumentLink`.

## Features

- **Event & Shift Attachments:** Upload, list, download, and detach files directly from event and shift forms (with automatic `enctype="multipart/form-data"` enhancement for stock ephios templates).
- **Target-Driven Access Control:** Visibility and edit permissions follow the attached target record (`core.view_event` / `core.change_event` for events and shifts, or `viewable_by(user)` / `may_change(user)` for custom carrying models).
- **Shared Files & Safe Cleanup:** Copying a shift links the copy to the same stored file without duplicating storage; unlinking removes only the link and cleans up the underlying file on transaction commit only when no links remain.
- **Document Library Views:** Manage uploaded files at `/files/` (mounted separately from stock `ephios.plugins.files`'s `/documents/` routes to avoid URL collisions), with upload size limits (30 MiB) and quota enforcement via `settings.GET_USERCONTENT_QUOTA`.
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

- **Storage quota:** Uses stock ephios's `settings.GET_USERCONTENT_QUOTA()` (controlled by `MEDIA_FILES_DISK_QUOTA` in the ephios environment), with a safe fallback to measuring `MEDIA_ROOT` if `GET_USERCONTENT_QUOTA` is not defined.
- **Permissions:** Assign the **Can change files** group permission (granting `documents.add_document`, `documents.change_document`, and `documents.delete_document`) via ephios group settings.
- **Optional `event_copy` hook:** If a fork or future version of ephios provides `ephios.core.signals.event_copy`, `ephios-documents` automatically connects to it to copy viewable event attachments. On stock `ephios 0.27.1`, `shift_copy` is connected and `event_copy` is safely skipped.

## Development & Testing

```bash
pytest
```
