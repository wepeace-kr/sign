# WEPEACE e-signature modules (Odoo 20.0 Community)

This repository publishes the source code of the e-signature modules that run on WEPEACE, under the GNU Affero General Public License v3 (see `LICENSE`).

| Module | What it is |
|---|---|
| `sign_oca` | OCA `sign_oca`, taken from [OCA/sign PR #169](https://github.com/OCA/sign/pull/169) (head `bff41961`), with WEPEACE fixes listed in `sign_oca/readme/WEPEACE.md` |
| `wepeace_sign` | WEPEACE additions: e-signature consent, decline / expiry / resend, filing of signed documents, signature certificate, Korean font |

Each tag `wepeace-sign-<commit>` is a snapshot of the files exactly as deployed from that internal commit. Only snapshots are published; development history is kept internally.

`wepeace_sign/static/fonts/NanumGothic.ttf` is NAVER Nanum Gothic, distributed under the SIL Open Font License 1.1.

---

위피스에서 운영하는 전자서명 모듈의 소스 코드입니다(AGPL-3.0). 태그마다 그 판에 운영에 올린 파일 그대로입니다.
