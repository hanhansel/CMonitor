# apps/branding.py
# =========================================================
# TEKS YANG BISA DISESUAIKAN (satu-satunya tempat)
# ---------------------------------------------------------
# - Format nomor tiket STS (STS Log)
# - Contoh isian server & email pengirim (Auto Email Settings)
# =========================================================

# Nomor tiket yang diketik angka saja (mis. "15") otomatis diformat.
#   {no} = angka yang diketik, {mm} = bulan 2 digit, {yy} = tahun 2 digit
TICKET_FORMAT = "{no}/{mm}/STS/{yy}"
TICKET_FORMAT_HINT = "X/MM/STS/YY"

SMTP_SERVER_EXAMPLE = "mail.domain.com"
SENDER_EMAIL_EXAMPLE = "support@domain.com"

# Dipakai di template sebagai {{ branding.<nama> }}
TEMPLATE_VALUES = {
    'ticket_format_hint': TICKET_FORMAT_HINT,
    'smtp_server_example': SMTP_SERVER_EXAMPLE,
    'sender_email_example': SENDER_EMAIL_EXAMPLE,
}
