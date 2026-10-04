import os
if os.environ.get('REVIEW_OFFLINE') == '1':
    from review_guard import install
    install()
