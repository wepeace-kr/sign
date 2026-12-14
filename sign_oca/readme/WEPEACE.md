# 위피스 메모 (OCA 로 돌려줄 때는 이 파일을 빼고 올린다)

oca-gen-addon-readme 는 이 파일 이름을 읽지 않는다. 위피스 #211 일 기록.

## 출처

- OCA/sign PR #169 (`20.0-mig-sign_oca`, logisteme/sign) head
  `bff419612381835eb52a89a604f53f2566180c6f` (2026-11-05). 2026-12-13 에 다시 받아
  같은 커밋임을 확인했다.
- 원본 그대로 들인 커밋: `e64b17ad`(PR #169 head `bff41961` 그대로)와 `2551c54b`(`.gitignore`
  로 빠진 `reports/` 를 `add -f`). 위피스 첫 고침 `4d2dfbdb` 가 두 원본 커밋 사이에 있다(순서
  e64b17ad → 4d2dfbdb → 2551c54b). 위피스 고침 커밋 하나가 파일 10개를 CRLF 로 바꿨고 `b18c5d46` 이
  원본처럼 LF 로 되돌렸으므로(b18c5d46 메시지의 ffe89de5 는 rebase 전 해시), 원본 대비 diff 는 `b18c5d46` 이후 상태로 떠야 줄바꿈 소음이 없다.
- 고친 곳은 첫 커밋(`git log -- infra/poc/addons/sign_oca` 의 첫 커밋)과의 diff 로 본다. `reports/` 는 `infra/poc/.gitignore` 의
  `reports/` 줄에 걸려 첫 커밋에서 빠졌고, 다음 커밋에서 원본 그대로 `git add -f` 로 들였다.
  이 폴더 파일을 새로 더할 때도 `-f` 가 필요하다.
- 공식 20.0 이 나오면 고정 커밋과 diff 를 떠서 아래 고침이 모두 들어갔는지 보고 갈아
  끼운다(docs/designs/211-esign-proposal.md 9절).
- 미머지 PR 에서 들인 까닭(oca-module-intake 5절): 공식 20.0 브랜치에 sign_oca 가 없고(2026-12-14 확인) PR #169 는 11-13 뒤 활동 없음·CI 미실행·CLA 미서명 2명이라 머지 시점을 알 수 없어 기다리지 못한다. 표준 설정·조합으로는 안 되고(#211 표준 검토 ①②) Enterprise sign 은 uninstallable 이다.

## 고친 곳

| 고침 | OCA PR |
|---|---|
| 남의 서명본 내려받기 막기(`/my/sign/<id>/download` 는 서명자·읽기 권한 있는 사람만, 아니면 404) | #176 (18.0) 이식 |
| `action_sign`: 서명자가 보낸 값은 `value` 만 받고 필수·역할·자리·종류는 요청에 저장된 값, 필수 칸 비우기 거부, 서명자 본인 또는 토큰 가진 사람만 | #176 (18.0) 이식 |
| 서명 순서(`sequence`·`sequence_policy`, 서식의 `sign.oca.template.role`, 차례가 온 서명자에게만 요청 메일) | #177 (18.0) 이식 — `_sql_constraints` 를 20.0 `models.Constraint` 로, 접근 권한을 20.0 `ir.access.csv` 로, 시험을 20.0(`group_ids`, 문자열 base64, `_test_user_groups`)에 맞춤 |
| 글자 칸 값 escape(reportlab Paragraph 가 값 안의 태그·이미지 경로를 읽음) | 새 PR 예정 |
| 서명자 토큰(`access_token`·`access_url`)과 기록의 토큰은 sign 관리자만 읽음, 보내기·서명 코드는 sudo 로 읽음 | 새 PR 예정 |
| 토큰 링크를 다른 사람으로 로그인한 상태에서 열거나 서명하면 거부하고 기록(`refuse`), 로그인하지 않은 사람·서명자 본인은 그대로 | 새 PR 예정 |
| `sign.oca.request.log` 읽기 규칙을 요청 규칙과 같게(팔로워·서명자만, 매니저는 전체, 회사 제한) | 새 PR 예정 |
| 기록에 브라우저(User-Agent, 512자까지) 칸, 기록 목록·증명서에 표시 | 새 PR 예정 |
| `/sign_oca/get_assets.js`: 스크립트 없는 묶음이면 빈 JS 를 돌려줌(301 반복 고침) | 새 PR 예정 |
| 요청·완료 메일을 서명자 언어로, 필드 유형·역할 이름 번역 가능(`translate=True`), `i18n/ko.po`, `i18n/sign_oca.pot` 를 20.0 에서 다시 뽑음(옛 pot 가 po 의 자리 주석을 덮어써 필드 유형·역할 번역이 안 들어갔다) | 새 PR 예정 |
| 완료 PDF 글자 칸 글꼴을 `sign.oca.request._get_text_font()` 로 정함(기본 Helvetica 그대로). 다른 글자 체계 글꼴은 이 메서드를 덮어 등록·반환 | 새 PR 예정 |
| 권한 그룹 `sequence` 10·20·30, 관리자 그룹에 `base.user_root`·`base.user_admin`(Odoo 표준 앱과 같게) | 새 PR 예정 |
| 증명서 시각을 요청 작성자 시간대(없으면 회사 시간대, 그것도 없으면 UTC)로, `_get_certificate_tz()` 로 바꿀 수 있음 | 새 PR 예정 |
| 서명본 내려받기(`/my/sign/<id>/download`)를 바로 내려줌(`ir.binary` stream, `attachment`). 예전에는 첨부에 영구 `access_token` 을 만들어 `/web/content` 로 넘겨, 링크를 가진 누구나 계속 열 수 있었다 | 새 PR 예정 |
| 서명 초대 알림을 superuser 가 회사 파트너 이름으로 보냄(`email_from` 은 요청 작성자). 보낸 사람이 작성자·`create_uid` 로 `mail.message` 에서 서명자 토큰 링크를 되읽지 못하게. 누가 보냈는지는 요청 채터 내부 메모(토큰 없음)와 `validate` 기록에 남음 | 새 PR 예정 |
| sign 사용자 쓰기 권한: 요청 `u`·서명자 `cud` 는 초안(`1_draft`)이고 작성자(`create_uid`)·담당자(`user_id`)인 요청과 그 서명자만(팔로워는 읽기만 — 20.0 은 자기를 팔로워로 넣을 때 읽기 권한만 본다)(20.0 은 쓰기에 읽기 규칙을 보지 않아, 보낸 요청의 서명자 `partner_id` 를 자기로 바꿔 대신 서명할 수 있었다). 서명자 `cud` 는 sign 관리자 줄을 따로 둠(관리자는 그대로). 보낸 뒤 바뀌는 칸은 `_write_flow_values()`(레코드 하나·칸 목록 한정 sudo)로, 취소는 작성자·담당자가 보낸 요청도 할 수 있게(`_check_cancel_access`), 완료(`2_signed`) 요청은 누구도 취소 못 함(관리자 포함, 화면 단추도 숨김, USAGE 에 정정·해지 문서를 새로 서명한다고 적음). 보낸 요청 채터에 글을 쓰도록 `_mail_post_access = "read"`(`account.move` 와 같음), 요청 이름은 초안에서만 고침 | 새 PR 예정 |
| sign 매니저(User: All Documents): 모든 초안 요청 `u`·서명자 `cud`, 보낸·완료 요청 취소, 보관·복원(`action_archive`/`action_unarchive` 를 덮어 `active` 칸 하나만 sudo). 완료 문서 내용은 매니저도 못 바꿈 | 새 PR 예정 |
| 팔로워 추가: 20.0 `message_subscribe` 는 다른 사람을 더할 때 쓰기 권한을 요구해(쓰기는 초안만) 보낸 요청에 못 더했다. 작성자·담당자와 매니저는 `_message_subscribe` 로 더함. 채터의 「팔로워 추가」 메뉴는 `hasWriteAccess` 로만 보여서 보낸 요청에서는 그대로 숨는다 | 새 PR 예정 |
| 흐름 칸 직접 쓰기 금지: 요청 `state`·`data`·`signatory_data`·`current_hash`, 서명자 `signed_on`·`signature_hash`·`latitude`·`longitude`·`secure_sequence_number`·`inalterable_hash` 는 `env.su`(서명 흐름의 `_write_flow_values`)만 씀(관리자 포함). 초안의 `data`·`signatory_data` 는 허용. 요청은 초안으로만 만들고, 만들 때 값은 `_prepare_create_values` 에서 봄(context `default_*`·`ir.default` 포함). 서명 흔적 칸은 `copy=False` — 취소한 요청을 복사하면 모두 다시 서명 | 새 PR 예정 |
| `get_info(access_token=...)`·서명 기록: 토큰을 `consteq` 로 맞춰 본 뒤에만 서명자 이름으로 기록(틀린 토큰이면 부른 사람 이름, 토큰 칸 비움) | 새 PR 예정 |
| 증명서 활동 기록의 「Partner」 칸을 기록의 `partner_id`(실제로 한 사람)로. 거부(`refuse`) 기록은 원래대로 증명서에 안 나옴(기록 자체는 남음) | 새 PR 예정 |
| `action_sign`: `items` 가 dict(값도 dict)가 아니면 `ValidationError`(500 대신) | 새 PR 예정 |
| 초대 메시지: 처음 보낼 때와 다음 차례 초대 모두 저장된 `invitation_message`(Html 필드, sanitize)를 씀. 예전에는 처음엔 str 이 escape 되고 다음 차례엔 HTML 로 나갔다 | 새 PR 예정 |
| 시험이 초대를 영어 제목 대신 서명자 링크로 찾음(ko_KR 이 깔린 DB 에서도 통과) | 새 PR 예정 |
| 요청·서명자·기록 읽기 규칙, 「서명」 단추(`_compute_signer_id`), 상단 서명 대기 건수를 **자기 partner** 기준으로(`user.partner_id`, 포털 목록 `get_sign_requests_domain` 과 같게). 예전에는 `commercial_partner_id` 라 사용자 partner 가 회사 밑에 걸리면 같은 회사 모든 사람의 요청(근로계약서 등)을 읽었고, 자기 요청에는 「서명」 단추가 안 보였다. 시험 `TestSignAccessCompanyContacts` | 새 PR 예정 |

## OCA PR 때 뺄 것

- `tests/common.py` 의 `SignOcaSeatMixin`: `wepeace_seat` 가 깔린 DB 에서 시험 사용자가 좌석 한도에
  막히지 않게 `wepeace.seat._wepeace_check` 를 끈다(`'wepeace.seat' in registry` 일 때만). 이 클래스와
  각 시험 클래스의 상속에서 뺀다.

## 하지 않은 것

- 완료 PDF 글자 칸 한글: 이 모듈은 기본 Helvetica 그대로(_get_text_font() 자리만 둠). 한글은 wepeace_sign 이 나눔고딕 TTF 를 등록해 _get_text_font() 를 덮어 처리한다(서버 이미지 Noto CJK 는 CFF 윤곽이라 reportlab 이 못 읽음).

## 글꼴

- 지금 모듈에 넣은 글꼴 없음. 글꼴 파일과 `_get_text_font()` 덮어쓰기는 위피스 쪽 모듈 몫.
