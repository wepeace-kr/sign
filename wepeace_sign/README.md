# wepeace_sign — 전자서명

오더 #211 B1·B2. 설계 정본 `docs/designs/211-wepeace-sign-design.md`. sign_oca(`infra/poc/addons/sign_oca`, 고친 곳은 그 모듈 `readme/WEPEACE.md`) 위에 얹는 **잎 모듈**이다 — 이 모듈에 기대는 모듈을 만들지 않는다(AGPL 이 번지지 않게). 의존 `sign_oca`·`wepeace_documents`, 자동 설치 안 함, 라이선스 AGPL-3.

## 하는 일

| 일 | 어디서 |
|---|---|
| 보낼 때 검사: 보관 문서 종류, 그 종류(또는 연결 기록 종류)의 기본 폴더, 종류가 요구하는 계약 날짜·거래처. 못 정하면 보내지 않는다 | `sign.oca.request.action_send` → `_wepeace_check_filing` |
| 보낼 때 원본 PDF 를 `wepeace_original_data` 에, 그 SHA-256 을 `wepeace_original_hash` 에 함께 보존(서명할 때마다 `data` 가 덮이므로). 사용자는 RPC 로도 못 쓰고(`env.su` 만), 한 번 남긴 뒤에는 서명 흐름도 못 바꾼다 | `action_send`, `write`, `_prepare_create_values` |
| 완료 증거 잠금: 기록 줄(`sign.oca.request.log`)은 누구도 고치지 못하고 서명 흐름(superuser)만 만든다(전자서명 관리자도 RPC 로 동의·서명 기록을 못 만듦) · 서명한 서명자와 완료 요청의 서명자 줄은 서명 흐름의 칸(`SIGNER_FLOW_FIELDS`, superuser) 말고는 못 고침 · 보낸 요청의 문서·원본 파일 첨부(`ir.attachment`, `res_field` = `data`·`wepeace_original_data`)는 superuser 말고는 고치거나 지우지 못함 | `SignRequestLog.create/write`, `SignOcaRequestSigner.write`, `models/ir_attachment.py` |
| 「문서함에 보관」·동의·거절·만료·다시 보내기는 요청 줄을 실제로 고쳐(`UPDATE … SET write_date = write_date`) 잠근다 — REPEATABLE READ 에서 잠금만 기다린 두 번째 거래는 첫 거래가 만든 줄을 못 보고 같은 일을 또 하므로, 대신 직렬화 실패로 다시 시도하게 한다. 서명(sign_oca `_lock_for_signature`, FOR UPDATE)도 서명하며 요청 줄을 고치므로 거절과 서로 직렬화된다. 실제 두 거래로 확인(2026-12-14, 서명자 둘): 거절 두 번 동시 → 거절 기록 1줄·「거절됨」, 둘째는 다시 시도 뒤 「닫힌 요청」 · 거절 먼저·서명 동시 → 서명 0·「거절됨」 · 마지막 서명 먼저·거절 동시 → 「완료」·거절 기록 0 · 앞 서명자 서명 먼저·다음 서명자 거절 → 서명 1·「거절됨」(차례대로 한 것과 같음) | `_wepeace_lock` |
| 마지막 서명 → 완료본과 완료 증명서(`sign_oca.action_report_signature_certificate`)를 **문서 두 건**으로 문서함 정본 보관: 같은 종류·폴더·세부 정보, 서명 요청 연결, 직원 연결(관련 레코드가 `hr.version` 이면 그 직원, `hr.employee` 면 그대로 — 서명자인 대표는 연결하지 않음), 태그 「전자서명」(xmlid `wepeace_sign.document_tag_esign`, 지워졌으면 태그 없이), 담당자 = 요청 담당자 | `_wepeace_file_documents` |
| 보관은 superuser(문서 관리자)로 그 요청 하나·두 파일만. 이미 연결된 문서가 있으면 다시 하지 않음. 실패(기본 폴더가 없어짐, 예상 못 한 오류 무엇이든)면 서명은 그대로 완료, 요청 채터 기록 + 담당자 할 일, 요청 폼 「문서함에 보관」 단추(보낸 사람·전자서명 매니저)로 다시. DB 충돌(직렬화 실패 등 `psycopg2.OperationalError`)은 삼키지 않고 올려 요청을 다시 시도하게 한다. 관련 레코드가 그 뒤 지워졌으면 증명서에서 그 줄만 뺀다 | `_wepeace_file_signed`, `action_wepeace_file_documents`, `report/signature_certificate.xml` |
| 서명하는 사람의 링크(`/sign_oca/document/…`)는 먼저 **동의 화면**(서버 화면, 스크립트 없음): 「이 문서를 전자서명으로 체결하는 데 동의합니다(전자서명법 제3조).」 체크 → `POST /wepeace_sign/consent/<서명자>/<토큰>`(CSRF) → 기록 `wepeace_consent`(서명자당 한 줄, 시각·IP·브라우저) → sign_oca 서명 화면. 동의 기록 없이 `action_sign`(포털 JSON·RPC) 은 거부. 보냄 상태가 아니면 「닫힘」 화면 | `controllers/main.py`, `SignOcaRequestSigner.action_sign` |
| 완료 증명서: 활동 기록에 「전자서명 동의」, 서명자 표에 동의 시각 열 | `report/signature_certificate.xml` |
| 서명이 하나라도 있는 요청(완료 포함), 서명한 서명자·완료 요청의 서명자, 그런 요청의 기록은 지울 수 없다(관리자·sudo 포함, `@api.ondelete`). 초안은 지워짐. 기록의 사용자 칸 `uid` 는 `ondelete='restrict'`(사용자를 지워 기록이 DB 에서 같이 지워지지 않게, sign_oca 는 cascade) | `_unlink_except_signed` 셋 |
| 완료 PDF 글자 칸 글꼴: 나눔고딕 | `_get_text_font()` |
| **거절(B2)**: 동의 화면의 「서명 거절」 → `GET/POST /wepeace_sign/decline/<서명자>/<토큰>`(CSRF, 사유 필수·2,000자까지, 동의 경로와 같은 토큰·로그인 사용자·서명 여부·상태·기한 검사). 요청은 「거절됨」(`4_refused`), 기록 `wepeace_decline` + 사유(`wepeace_reason`), 요청 채터 메모를 담당자·만든 사람에게 알림 「○○님이 「문서명」 서명을 거절했습니다. 사유: …」. 이미 서명한 사람·닫힌 요청은 거절 못 함 | `controllers/main.py`, `SignOcaRequestSigner._wepeace_decline` |
| **서명 기한(B2)**: 새 요청의 처음 값 = 오늘(회사 시간대) + 14일(의장 12-13), 초안에서만 바꿈, 지난 날짜로는 보내지 않음. 기한 날 끝까지 서명 가능. 초대 메일에 「서명 기한: 날짜」. 처음 값은 `default_get` 으로 넣어 **설치 전 요청은 기한 없음**(칸 기본값으로 두면 설치 때 옛 요청에 채워짐) | `default_get`, `action_send`, `views/portal_templates.xml` |
| **만료(B2)**: 예약 작업 「전자서명: 기한 지난 서명 요청 만료」(하루 1번) — 보냄 상태·기한이 회사 시간대(없으면 Asia/Seoul) 오늘보다 앞인 요청을 「만료됨」(`5_expired`)으로, 기록 `wepeace_expire`, 담당자 알림. id 순 500건씩 커밋(`_commit_progress`). 예약 작업이 돌기 전에도 링크는 만료 화면이고 동의·거절·서명은 거부 | `_cron_wepeace_expire`, `_wepeace_is_expired` |
| **다시 보내기(B2)**: 보냄(확인창 뒤 지금 요청 취소)·취소·거절됨·만료됨에서. 보존 원본(해시 대조)으로 새 초안 — 서명자·순서·서명 자리(값은 비움)·종류·계약 날짜·관련 레코드·팔로워를 옮기고, 앞 서명이 찍힌 `data` 는 쓰지 않는다. 두 번 눌러도 새 요청 하나(`wepeace_resent_from_id`, 이 연결은 이 단추만 씀). 옛 요청 기록 `wepeace_resend`, 양쪽 채터에 서로 링크. 보낸 사람·전자서명 매니저만. 원본 보존 전에 일부 서명된 옛 요청은 거부(원본 문서로 새 요청) | `action_wepeace_resend` |
| **완료 문서 잠금(B2 고침)**: 「서명 완료」 요청은 관리자·admin·sudo·서명 흐름도 칸을 못 바꾼다 — 열어 두는 칸은 `active`(보관)·팔로워·활동, 보관 전의 종류·계약 날짜(보관 뒤에는 sudo 도 막힘)뿐. 채터 글은 써지고(글 쓰기는 요청을 고치지 않음) `message_ids` 로 지우기는 막힘. 서명자를 그 요청에 새로 붙이거나 다른 요청에서 옮겨 오기·지우기 막힘(sudo 포함). 문서·원본 첨부(`data`·`wepeace_original_data`)는 superuser 도 못 고치고 못 지움(마지막 서명은 상태가 바뀌기 전에 문서를 씀). 「서명 완료」「거절됨」「만료됨」은 sudo 로도 취소 못 함. **예외 길**: ① sign_oca 자체 시험 중(`wepeace_rules_off`) ② 모듈 지울 때 거절됨·만료됨 → 취소(Odoo `write`, 잠금은 서명 완료에만) — 첨부는 남음 ③ 첨부 저장소 옮기기(`ir.attachment._migrate` 안에서만 거는 모듈 객체 표시(`is` 비교 — RPC·서버 작업 context 로 못 만듦) + superuser + 쓰는 칸 ⊆ raw·datas·mimetype + 새 내용 checksum = 지금 checksum) ④ 연락처 합치기(`base.partner.merge.automatic.wizard._update_reference_fields` 안에서만 거는 `PartnerMerge(합쳐지는 연락처, 남는 연락처)` 표시 + superuser + 바뀌는 칸이 `record_ref` 하나·옛 값 ∈ 합쳐지는 연락처·새 값 = 남는 연락처, 채터에 「연락처 합치기로 … 바뀜」 메모) ⑤ 첨부 접근 토큰(superuser, 쓰는 칸 ⊆ access_token — mail 이 큰 첨부를 링크로 보낼 때 `generate_access_token`). 서명자는 기본값(`default_request_id`)으로 붙여도 만든 뒤 검사로 거부 | `SIGNED_WRITABLE_FIELDS`, `write`, `_check_cancel_access`, `models/ir_attachment.py`, `models/base_partner_merge.py` |
| 거절 자격(B2 고침): 지금 서명할 차례인 서명자(`_is_signing_turn`)만. 다음 순서 서명자는 동의 화면에 「서명 거절」 단추가 없고 거절 경로는 닫힘 화면, 「한 명만 서명(any)」 순서에서 다른 사람이 서명했으면 링크 자체가 닫힘 화면. 거절 직전에 다른 쪽이 닫으면 오류 대신 닫힘 화면 | `_wepeace_may_decline`, `controllers/main.py` |
| 만료 예약 작업은 요청마다 savepoint — 하나가 실패(직렬화 실패 포함)해도 기록만 남기고 나머지를 만료. 기한 칸 인덱스(`btree_not_null`). 기한 지난 「보냄」을 다시 보내면 원 요청은 취소가 아니라 「만료됨」(기록 expire) | `_cron_wepeace_expire`, `action_wepeace_resend` |
| 화면 손질(B2 고침): 동의 체크 상자는 브라우저 기본 상자(서명 화면 묶음에서 Bootstrap 상자가 안 그려짐) · 초대 메일 머리글 「내 서명 요청」(메일 배치의 모델 이름, context `wepeace_sign_model_description` 일 때만 `message_notify` 에 넣음) · 서식으로 만든 요청은 서식 파일 이름을 물려받음(sign_oca 는 비워 둠 → 증명서 「파일 이름」 빈칸이었음) · 증명서 날짜 `2026-12-14 14:50:00` · 거절된 요청 폼 「거절 사유」(마지막 거절 기록, 읽기 전용) | `views/portal_templates.xml`, `models/mail_thread.py`, `_prepare_create_values`, `report/signature_certificate.xml`, `wepeace_decline_reason` |
| **표현식 서명자와 템플릿 렌더링 제한(#211 B)**: 위피스는 「템플릿 렌더링 제한」을 켜 두어 메일 서식 편집기 그룹이 아닌 사람은 민감한 식을 렌더하지 못한다. 전자서명이 쓰는 고정 식 두 개만 Odoo 표준 허용 목록(`mail_allowed_qweb_expressions`)에 더한다 — `hr.version` 의 `object.employee_id.work_contact_id.id`(근로계약서 직원 서명자), `res.partner` 의 `object.id`(연락처 서식). 허용 식은 식 평가(safe_eval) 없이 칸만 차례로 읽고(보내는 사람 권한, 읽을 수 없는 레코드면 거부), 그 판정은 누구에게나 같다. **다른 식을 쓰는 역할로 보내려면 보내는 사람이 메일 서식 편집기여야 한다**(Odoo 표준 그대로 — 전자서명 관리자라도 편집기가 아니면 그 식은 막힌다) · 레코드에서 요청을 만들 때(여러 레코드면 하나라도 못 읽으면 전체 거부)와 초안 서명자 줄에서 역할로 계산할 때는 보내는 사람이 그 레코드를 읽을 수 있는지 먼저 확인한다(`object.id` 는 칸을 읽지 않으므로) · 요청의 계약 날짜도 관련 레코드(`hr.version`)를 거는 사람이 그 계약을 읽을 수 있을 때만 복사하고, 못 읽거나 없으면 비운다(만들 때는 계산, 나중에 바꿀 때는 `write` 에서 그 사람으로 — 저장 계산 칸이 다른 사용자 env 의 flush 에서 다시 돌지 않게) · 알려진 한계: QWeb 칸의 공백 든 `t-out=" object.id "` 는 허용 판정은 지나도 Odoo 본체 regex 치환(`mail_render_mixin.py:511`)이 공백을 받지 않아 바뀌지 않는다(본체 성질, 고치지 않음) | `models/hr_version.py`, `models/res_partner.py`, `models/sign_oca_template.py`, `models/sign_oca_role.py`, `tests/test_sign_role_expression.py` |
| 서명 단추 「서명」: 요청 폼·목록·서명자 폼(view 상속)과 문서 안 Owl 단추(`oca_sign_oca.SignatureButtons` 상속). 앱·메뉴 이름은 「전자서명」 그대로(sign_oca 에서는 둘 다 msgid `Sign`) | `views/sign_oca_request_views.xml`, `static/src/xml/sign_oca_pdf.xml` |
| 설치 때 회사 설정 「서명 끝나면 서명자에게 완료본 보내기」를 켬(결정 B8), 설치 뒤 만든 회사도 처음 값이 켜짐. `-u` 로는 이미 있는 회사를 다시 켜지 않음 | `__init__.py` post_init_hook, `models/res_company.py` |

새 칸(B2): 요청 상태 `4_refused`·`5_expired`, `wepeace_expire_date`·`wepeace_resent_from_id`, 기록 동작 `wepeace_decline`·`wepeace_expire`·`wepeace_resend`·칸 `wepeace_reason`. 예약 작업 `wepeace_sign.ir_cron_wepeace_sign_expire`. 화면: 요청 폼 「다시 보내기」·「서명 기한」·「다시 보낸 원래 요청」, 검색 「거절됨」「만료됨」, 기록 목록 「사유」.

새 칸(B1): 서식 `wepeace_document_type_id`, 요청 `wepeace_document_type_id`(서식에서 물려받음, 초안에서만 바꿈)·`wepeace_date_start`/`wepeace_date_end`(관련 레코드가 `hr.version` 이면 계약 날짜, 종류가 요구할 때만 보임)·`wepeace_original_data`·`wepeace_document_count`·`wepeace_is_filed`·`wepeace_require_dates`, 서명자 `wepeace_consent_date`(계산), 기록 `action` 에 `wepeace_consent`. 새 메뉴·설정 칸 없음.

### sign_oca 자체 시험과 함께 깔릴 때

sign_oca 시험은 sign_oca 흐름만 본다(보관 종류·동의 화면·보관·글꼴을 모름). 그 시험이 도는 동안만(`odoo.modules.module.current_test` 의 `test_module == 'sign_oca'`) 이 모듈의 규칙을 끈다 — `wepeace_rules_off()`. 운영에서는 늘 거짓(테스트 실행기만 이 값을 정함, RPC·context 로 못 바꿈).

**운영 서버 프로세스에서 sign_oca 시험을 돌리지 않는다.** `current_test` 는 프로세스 전역 값이라, 운영 Odoo 프로세스 안에서 sign_oca 시험이 도는 동안에는 같은 프로세스의 실제 요청에도 이 모듈의 규칙(동의·잠금·삭제 거부)이 꺼진다. 시험은 늘 따로 띄운 시험 DB·프로세스에서(`scripts/checks/odoo_local_test.sh`).

### 지울 때(uninstall)

요청 상태 「거절됨」「만료됨」은 sign_oca 의 「취소」(서명 없이 닫힘)로 바뀐다 — 왜 닫혔는지는 기록 줄이 남긴다. 이 모듈이 기록에 더한 동작 값(`wepeace_consent`·`wepeace_decline`·`wepeace_expire`·`wepeace_resend`)은 모듈을 지워도 **줄을 지우지도, 다른 동작으로 바꾸지도 않는다**(`ondelete` = 아무것도 안 하는 함수 `_keep_log_lines`). 값은 DB 에 그대로 남고 화면에는 이름 없이 보이며, 다시 깔면 이름이 돌아온다. sign_oca 의 동작 값 중 「동의」와 뜻이 같은 것이 없어 바꿔 넣으면 기록이 거짓이 된다.

## AGPL 소스 링크

서명하는 사람의 위피스 화면(동의·닫힘) 바닥글에 「이 전자서명 기능은 공개 소프트웨어(AGPL-3)입니다. 소스 코드」. 주소는 시스템 매개변수 `wepeace_sign.source_url`(데이터로 만들지 않음 — 비어 있으면 바닥글을 숨긴다). 위피스 GitHub 조직 저장소가 생기면 그 고정 주소를 넣는다(의장 12-13, 결정 B5). sign_oca 의 Owl 서명 화면에는 넣지 않는다(서명자는 늘 동의 화면을 먼저 지난다).

## 글꼴 — 나눔고딕

| | |
|---|---|
| 파일 | `static/fonts/NanumGothic.ttf` (TrueType, `glyf` 윤곽 — reportlab 이 읽음. 서버 이미지 Noto CJK 는 CFF 라 못 읽음) |
| 출처 | 네이버 한글 공식 배포 `https://hangeul.naver.com/hangeul_static/webfont/zips/nanum-gothic.zip` 안의 `NanumGothic.ttf` (2026-12-13 받음, 판 `Version 3.021`) |
| SHA-256 | zip `9cea4aa259826001727cdcbed34387acd7924079246f9fbb2bd0d0c650bbd312` · `NanumGothic.ttf` `48a28e97b34fc8e5b157657633670cd1b7de126cfc414da65ce9c3d5bc8be733` (4,691,820 바이트) |
| 라이선스 | SIL Open Font License 1.1 — 네이버 고객센터 「나눔글꼴 라이선스」(`https://help.naver.com/service/30016/contents/18088`). `static/fonts/OFL.txt` 는 Google Fonts 저장소 `ofl/nanumgothic/OFL.txt`(SHA-256 `eeacf16032901d0ed0456876ec77b8f0fda6b3fecec7d972f8543eb602e6c30f`, 저작권 NHN·예약 글꼴 이름 Nanum 포함) 그대로. 글꼴 파일은 고치지 않았다(예약 이름 조항) |
| Google Fonts 판을 쓰지 않은 까닭 | `ofl/nanumgothic/NanumGothic-Regular.ttf`(SHA-256 `76f45ef4…2d31`)에는 한자(計·約)와 ①② 가 없다(글자 11,827). 네이버 판은 17,666 자로 한자·①②·※ 가 다 있다 |
| 심는 방식 | reportlab `TTFont` 는 **쓴 글자만 부분 글꼴로** 심는다 — PDF 의 `/BaseFont /AAAAAA+NanumGothic`(시험 `test_text_font_korean`) |
| 크기 | 「홍길동 計約 ①② ※」 한 칸을 쓴 1쪽 PDF: 나눔고딕 18,953 바이트, 같은 PDF 를 Helvetica 로 1,016 바이트(원본 1,174) — 쓴 글자 수에 따라 늘고 글꼴 전체(4.7MB)가 들어가지 않는다. 모듈 크기는 글꼴 파일만큼(약 4.7MB) 는다 |
| 확인한 글자 | 「홍길동 計約 ①② ※」 — 모든 글자가 글꼴 cmap 에 있고 부분 글꼴로 심김(시험) |

## 시험

`tests/test_wepeace_sign.py`(HttpCase, `SignOcaSeatMixin`) — 관문 G1(직원 연락처가 회사 밑일 때 남의 근로계약서 요청·서명자·기록·묶기·내보내기·포털 목록·내려받기 안 보임, 본인·대표는 단추 보임)·G2(보관 문서는 그 직원·문서 관리자만, 폴더에 「전체 / 보기」 줄이 있으면 모두 보인다는 것도 고정)·G3(완료본 메일은 서명자에게만, 요청 채터에 안 붙음), 보관(근로·계약·`hr.version` 날짜·서식 종류·대표 미연결·해시=체크섬·증명서에 동의·실패 뒤 단추·두 번 불러도 한 번), 원본 보존, 동의(없으면 서명 거부, 두 번 눌러도 한 줄, CSRF, 남의 로그인 거부, 닫힘 화면, 소스 링크), 삭제 거부, 글꼴, 단추 이름(ko_KR 이 깔린 DB 에서).
