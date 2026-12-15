{
    'name': '위피스: 전자서명',
    'version': '20.0.1.2.0',
    'summary': '서명이 끝난 문서와 완료 증명서를 문서함 정본으로 보관하고, 서명 전에 전자서명 동의를 받는다',
    'description': 'sign_oca 위에 얹는 잎 모듈(이 모듈에 기대는 모듈을 만들지 않는다). '
                   '서명이 끝나면 완료본과 완료 증명서를 서식·요청에 정한 문서 종류로 문서함에 정본 보관하고 '
                   '직원·거래처·서명 요청에 연결하며 「전자서명」 태그를 단다. 서명하는 사람은 서명 화면 앞 동의 화면에서 '
                   '전자서명 동의(전자서명법 제3조)에 체크해야 서명할 수 있고, 동의는 시각·IP·브라우저와 함께 기록과 증명서에 남는다. '
                   '보낼 때 원본 PDF 를 따로 보존하고, 서명이 끝난 요청·서명자·기록은 지울 수 없다. '
                   '서명하는 사람은 사유를 적어 서명을 거절할 수 있고, 서명 기한(기본 14일)이 지나면 요청이 만료되며, '
                   '보낸 사람은 보존한 원본에서 「다시 보내기」로 새 요청을 만든다. '
                   '완료 PDF 글자 칸은 나눔고딕(OFL 1.1)으로 찍는다. 오더 #211.',
    'author': '위피스 주식회사',
    'website': 'https://wepeace.co.kr',
    'category': 'Productivity/Documents',
    'license': 'AGPL-3',
    'depends': ['hr', 'sign_oca', 'wepeace_documents'],
    'data': [
        'data/wepeace_sign_data.xml',
        'data/ir_cron_data.xml',
        'views/sign_oca_request_views.xml',
        'views/sign_oca_template_views.xml',
        'views/portal_templates.xml',
        'report/signature_certificate.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'wepeace_sign/static/src/xml/sign_oca_pdf.xml',
        ],
        'oca_sign.assets_frontend_sign': [
            'wepeace_sign/static/src/xml/sign_oca_pdf.xml',
        ],
    },
    'post_init_hook': '_wepeace_sign_post_init',
    'installable': True,
    'auto_install': False,
}
