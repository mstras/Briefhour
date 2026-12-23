#!/bin/sh
# Runs every suite in its own interpreter (each uses a fresh temporary database). Exits non-zero on any failure.
cd "$(dirname "$0")"
for t in test_flow.py test_v2.py test_api.py test_security.py test_accounts.py test_google.py test_mailsetup.py test_branding.py test_hosthdr.py test_billing.py test_money.py test_disputes.py; do
  echo "== $t"
  out=$(python -I "$t" 2>&1) || { echo "$out" | grep -v "httpx INFO" | tail -40; exit 1; }
  echo "$out" | grep -v "httpx INFO" | tail -2
done
