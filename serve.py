import os
import app as app_module

if __name__ == "__main__":
    port = int(os.getenv('PORT', '5000'))
    # Mobile-first: HTTPS by default so phone browsers allow Location.
    scheme, ssl_ctx = 'http', None
    if os.getenv('USE_HTTPS', '1') == '1':
        try:
            import cryptography  # noqa: F401
            ssl_ctx, scheme = 'adhoc', 'https'
        except Exception:
            print("WARNING: 'cryptography' missing — HTTP fallback (no phone GPS).")
    print(f"PHONE (same Wi-Fi): {scheme}://{app_module.lan_ip()}:{port}  (accept the cert warning once)")
    app_module.app.run(debug=False, host="0.0.0.0", port=port, ssl_context=ssl_ctx)
