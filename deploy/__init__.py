"""
deploy/ — script vận hành chạy trên host EC2 (bộ deploy phần 3, 2026-11-20).

Host KHÔNG có venv của dự án: phần Python ở đây chỉ dùng thư viện chuẩn và phải
chạy được với python3 hệ thống (Amazon Linux 2023: 3.9) → không dùng cú pháp
3.10+ (match, `X | Y` lúc chạy, zip(strict=)).
"""
