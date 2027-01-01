# Lumen Drive

The server interface follows Panorama and the shared theme tokens. Navigation
and collapsible folders are on the left, files in the middle, preview and
properties on the right, or in a dialog on narrow views.

Drive contains user files. Conversation context, memory, note attachments and
task results stay in their apps. For results, **Save to Drive** creates
an independent copy. Existing authorized app references are
kept. [Storage classes and origin](storage.md#visibility-and-usage).

## Sharing with other Lumen users

File actions → **Share**, or open a folder → **Share folder**.
The owner enters the email of an existing active account on the same
server. The right is **View and download** or **Edit**.
This does not create public links or invitations for new accounts.

Recipients find the content under **Shared with me**. Folder shares include
subfolders and files added later. Private parent folders, neighboring
files and other Lumen data stay hidden. Your own files stay under
**My files**. Shared files stay stored with the owner.

The owner removes direct shares in the share dialog. Inherited access
is shown with the respective folder and managed there. Removing a
direct file share does not cancel folder access that is also inherited.
The link copies the address of the selected file or folder;
it grants no rights itself. Sign-in and a current share are required.

Editing allows renaming, new file versions and the trash. In
shared folders, recipients can also create files and subfolders
and move content within writable folders of the same owner.
Private parent and neighboring folders stay hidden. Only the owner manages
the shares and changes the right. Changes of rights and running uploads
check the current share; outdated share identifiers are rejected.

File shares refer to the file family and are kept across new versions.
Revocation, trash or moving out of the shared folder
ends the access that came from it. Desktop sync then discards outdated
inventory cursors. Copies already downloaded cannot be recalled.

## Deleting files for good

Open **Drive → Trash** in the browser. Until you confirm, you can restore the
files. The Photos window of a connected desktop empties the photo trash the same
way. Deleting for good is your own act: never a task, a paired program or MCP.

- For one file, choose **Delete for good** in the file’s menu. You also find
  the same action in the file’s detail view and after selecting several files.
- **Empty trash** covers your whole personal trash and that of the
  projects you manage, including the folders in it, even during a search or on
  further pages. Entries of a project say which project. Photo libraries and
  other people’s content are kept.
- Check the names, the number of versions and the affected direct shares. Only
  **Delete for good** removes all listed versions irreversibly
  from Drive. With **Cancel**, the close button or Escape, everything stays.

If the confirmed set changes, you check the list again. An entry that is still
needed, such as a file with read marks, can block the whole
action. Then select the remaining files one by one. When you empty the trash and
such an entry belongs to a project, that project’s trash stays and is named, and
the rest is deleted. Direct shares of deleted entries are dropped, in a project
also those other members gave. The rights on remaining
parent folders do not change because of this.

The server cleans up unused data later. Other references to the same
storage object can prevent the space from being freed. Local copies and
backups are not deleted by this action.

### What happens to connected folders

From Lumen Desktop 1.2.0-270, the sync can confirm a permanent deletion
in your own account and in your projects. It moves an unchanged copy to
`.lumen-drive/history` in the connected folder. Files you edited or
moved locally are kept. Other files keep syncing.

In Lumen Files, open **Synced folders → More → Resolve conflicts**.
**Upload as a new file** creates a new file without the earlier
direct shares. The rights of the target folder apply. **Move to history**
keeps the local version in the history. Confirm only the action you want
and start the sync. If there were changes in the meantime, you check again.

If the target no longer exists or the name is taken, back up the local
version before deciding. If needed, deliberately move it to a
valid target with a free name. A removed subfolder is not
created again automatically. If the connected root folder itself is missing, choose
a new connection after backing up.

### When desktop sync stops

With older desktop versions, the sync of the affected folder can
stop after a permanent deletion with “Incomplete Drive inventory”.
Further changes from this folder then do not arrive either.
First check and back up the local folder including history and changes
not yet transferred. Update Lumen Desktop first and start the sync again.
Leave the old folder in place. If the sync still stops and the
server folder still exists, you can unlink the previous assignment
and connect it with a **new, empty** local folder.
Then compare both folders and take over only the changes
you want to keep. Connecting the filled old
folder again can upload deleted files once more.

## Existing features

Upload and drag and drop, search, list/grid, multiple selection, favorites,
nested folders, renaming and moving, recoverable trash,
versions and properties are kept. Reader and Lumen context check
the rights on the specific file. Received sources can feed personal
Lumen answers. Conversations with additional readers do not inherit this share.
A folder, or several selected files, download as one ZIP
(`GET /api/files-zip?folder=<id>` or `?file=<id>&file=<id>`). The server writes it
while sending it, stores nothing and sets no size limit; every file is read with
the same rights as its single download. If one cannot be read, the download breaks
off instead of ending with a file missing.
Server directories remain a separate path.

## Technical compatibility

There is no global area selection. Ownership and rights go through
`data_owner` and project memberships. New shares in `drive_shares`
do not create a membership.
The additional RLS rights apply only to normal user files
and shared folders. Editor rights give no access to other app data
or to share management. Only signed-in individual users can grant shares; model
and device tools cannot extend this access on their own.

Existing `/api/files` and `/bridge/drive` routes and file IDs stay valid.
The server app is called Lumen Drive; the native file manager is called Lumen Files.

## Verification

`tests/test_drive_sharing.py` checks single files, folder inheritance, existing and
future subfolders, non-owners, version changes, favorites, revocation of rights,
closed downloads, editor rights, downgrade during an upload and native cursors. Search and transport contracts stay in
`test_drive_search.py` and `test_drive_sync.py`. The browser cases in
`web/tests/drive-sharing.browser.js` check owner and recipient, conflicts,
keyboard focus, protected folder links and four themes in narrow and wide views.
