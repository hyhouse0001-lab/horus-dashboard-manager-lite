# DBM 0.3.88: deleting whole pages in one approval

Deleting a large page used to exceed the compact preview limit, because every line of the page was listed. The preview now names each deleted page above the diff and shows it as one entry with its SHA-256 and size.

- Only a page whose own, unique path is gone from the proposal is summarized. Changed and added content is still listed line by line.
- The 240,000-character preview limit and all other limits are unchanged.
- "View complete, unabridged diff" still lists every line of a deleted page.
- Approval, base hash check, backup, verification and restore are unchanged. Nothing changes until the owner approves a proposal.
