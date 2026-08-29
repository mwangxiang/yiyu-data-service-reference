# Public attachment contents

The upstream ZIP is intentionally allowlisted. It contains only:

- the full cross-platform Data Service RFC;
- competitor/API design research;
- `upstream-reference/contract`;
- `upstream-reference/server`;
- `upstream-reference/client`;
- `upstream-reference/mobile`;
- synthetic fixtures, tests, deployment examples, licenses, and checksums.

It excludes:

- all real `.penny` backups and decrypted JSON;
- APK/IPA files and extracted bytecode;
- real WebDAV credentials, URLs containing user information, and tokens;
- user account names, transaction values, remarks, images, IDs, and counts;
- local absolute paths and temporary files;
- compatibility decryption keys or private security findings;
- the private runtime cache/audit data of the temporary WebDAV Bridge.

Private security findings, if disclosed to the author, must use a separate
non-public channel and a different attachment.

