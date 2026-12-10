"""Tests for all built-in facts and table-driven features (Rule Language §1.5, §1.6, §2)."""

from __future__ import annotations

from datetime import datetime

from nightwatch.features import FactContext
from nightwatch.keywords import FEATURE_SPECS
from tests.helpers import DEFAULT_CUSTOMER, make_login, make_transfer


def _ctx(cur: dict, hist: list[dict], bal_before: int = 50000, fraud_payees: set[str] | None = None) -> FactContext:
    dt = datetime.fromisoformat(cur["ts"])
    stamped_hist = []
    for h in hist:
        h_dt = datetime.fromisoformat(h["ts"])
        stamped_hist.append({**h, "_t": int(h_dt.timestamp()), "_dt": h_dt})
    return FactContext(
        cur=cur,
        cur_dt=dt,
        cur_t=int(dt.timestamp()),
        hist=stamped_hist,
        bal_before=bal_before,
        fraud_payees=fraud_payees or set(),
    )


def test_all_49_feature_keywords_present():
    assert len(FEATURE_SPECS) == 49


def test_builtin_facts_and_zero_avg_monthly_out():
    cust = {**DEFAULT_CUSTOMER, "avg_monthly_out": 0, "home_geo": "Rajshahi"}
    ben_add = {
        "session_id": "S-1",
        "seq": 2,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "BENEFICIARY_ADD",
        "customer": cust,
        "beneficiary": {"account_id": "X-771", "bank": "EBL", "name": "Rakib"},
    }
    tr = make_transfer(
        seq=3,
        ts="2026-12-10T23:12:45+06:00",
        amount=1500,
        cp_account_id="X-771",
        first_seen="2026-12-07",
        geo="Dhaka",
        customer=cust,
    )
    c = _ctx(tr, [ben_add], bal_before=42000, fraud_payees={"X-771"})
    assert c.get("account.balance") == 42000
    assert c.get("txn.hour") == 23
    assert c.get("txn.geo_is_home") is False
    assert c.get("txn.amount_pct_of_monthly_avg") == 150000  # 1500 * 100 // max(1, 0)
    assert c.get("counterparty.is_new") is False
    assert c.get("counterparty.first_seen_days") == 3
    assert c.get("counterparty.confirmed_fraud") is True
    assert c.get("counterparty.mins_since_beneficiary_add") == 72  # floor(72m45s)

    # CARD_TXN has no geo -> txn.geo_is_home is missing, counterparty.* is missing
    card = {
        "session_id": "S-1",
        "seq": 4,
        "ts": "2026-12-10T23:15:00+06:00",
        "received_at": "2026-12-10T23:15:00+06:00",
        "type": "CARD_TXN",
        "customer": cust,
        "account_id": "A-100",
        "amount": 50,
        "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        "entry_mode": "POS",
    }
    cc = _ctx(card, [])
    assert cc.get("txn.geo_is_home") is None
    assert cc.get("counterparty.is_new") is None
    assert cc.get("counterparty.confirmed_fraud") is None


def test_inclusive_window_boundaries_and_inc_features():
    hist = [
        # Exactly 10m00s before cur (included in 10m window!)
        make_transfer(seq=2, ts="2026-12-10T22:00:00+06:00", account_id="A-100", amount=1000, cp_account_id="X-1", memo="first"),
        # 10m01s before cur? Wait: ts must increase, so let's put one at 21:59:59 before 22:10:00 -> excluded!
        # Let's order properly: 21:59:59 (seq 2), 22:00:00 (seq 3), 22:05:00 (seq 4, null memo)
    ]
    hist = [
        make_transfer(seq=2, ts="2026-12-10T21:59:59+06:00", account_id="A-100", amount=2000, cp_account_id="X-1", memo="old"),
        make_transfer(seq=3, ts="2026-12-10T22:00:00+06:00", account_id="A-100", amount=1000, cp_account_id="X-1", memo="boundary"),
        make_transfer(seq=4, ts="2026-12-10T22:05:00+06:00", account_id="A-100", amount=3000, cp_account_id="X-1", memo=None),
        make_login(seq=5, ts="2026-12-10T22:08:00+06:00", success=False),
    ]
    cur = make_transfer(seq=6, ts="2026-12-10T22:10:00+06:00", account_id="A-200", amount=4000, cp_account_id="X-1")

    # On A-200: check senders_15m (inc=True) vs payers_60m (inc=False) for cp X-1
    c_cp = _ctx(cur, hist)
    assert c_cp.get("f.senders_15m") == 2  # A-100 + current A-200
    assert c_cp.get("f.payers_60m") == 1   # only A-100 (current excluded)
    assert c_cp.get("f.cp_senders_30m") == 2
    assert c_cp.get("f.senders_to_cp_60m") == 2

    # On A-100 at 22:10:00
    cur_a100 = make_transfer(seq=6, ts="2026-12-10T22:10:00+06:00", account_id="A-100", amount=4000, cp_account_id="X-2")
    c_100 = _ctx(cur_a100, hist)
    assert c_100.get("f.out_count_10m") == 2      # seq 3 (22:00:00 exact boundary) & seq 4; seq 2 (21:59:59) excluded
    assert c_100.get("f.out_count_15m") == 3      # seq 2, 3, 4
    assert c_100.get("f.out_sum_30m") == 6000     # 2000+1000+3000
    assert c_100.get("f.out_sum_30m_inc") == 10000  # + 4000
    assert c_100.get("f.last_memo") is None       # latest transfer seq 4 has no memo!
    assert c_100.get("f.cust_amt_60m") == 6000    # LOGIN seq 5 has no amount and is skipped
    assert c_100.get("f.card_30m") is None        # TRANSFER has no card_id -> missing!

    # Extra unlisted non-int "amount" field on LOGIN must not crash f.cust_amt_60m
    hist_with_bad_login = [*hist, {**make_login(seq=9, ts="2026-12-10T22:09:00+06:00"), "amount": "ignored"}]
    assert _ctx(cur_a100, hist_with_bad_login).get("f.cust_amt_60m") == 6000


def test_every_single_one_of_the_49_features():
    cust = {**DEFAULT_CUSTOMER}
    hist = [
        {
            "session_id": "S-1", "seq": 2, "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00", "type": "SIM_SWAP", "customer": cust,
        },
        {
            "session_id": "S-1", "seq": 3, "ts": "2026-12-10T22:05:00+06:00",
            "received_at": "2026-12-10T22:05:00+06:00", "type": "DEVICE_CHANGE", "customer": cust,
            "old_device_id": "D-0", "new_device_id": "D-1",
        },
        {
            "session_id": "S-1", "seq": 4, "ts": "2026-12-10T22:10:00+06:00",
            "received_at": "2026-12-10T22:10:00+06:00", "type": "PASSWORD_RESET", "customer": cust,
            "device_id": "D-1", "method": "CALL_CENTER",
        },
        make_login(seq=5, ts="2026-12-10T22:15:00+06:00", success=False, device_id="D-1"),
        make_login(seq=6, ts="2026-12-10T22:20:00+06:00", success=True, device_id="D-2"),
        {
            "session_id": "S-1", "seq": 7, "ts": "2026-12-10T22:22:00+06:00",
            "received_at": "2026-12-10T22:22:00+06:00", "type": "LOGIN",
            "customer": {**cust, "id": "C-OTHER"}, "device_id": "D-1", "geo": "Dhaka", "success": True,
        },
        {
            "session_id": "S-1", "seq": 8, "ts": "2026-12-10T22:25:00+06:00",
            "received_at": "2026-12-10T22:25:00+06:00", "type": "BILL_PAY", "customer": cust,
            "account_id": "A-100", "amount": 500, "biller_category": "GAS",
        },
        {
            "session_id": "S-1", "seq": 9, "ts": "2026-12-10T22:28:00+06:00",
            "received_at": "2026-12-10T22:28:00+06:00", "type": "MFS_CASHOUT", "customer": cust,
            "account_id": "A-100", "amount": 12000, "agent_id": "AG-1", "geo": "Dhaka", "memo": "cash memo",
        },
        {
            "session_id": "S-1", "seq": 10, "ts": "2026-12-10T22:30:00+06:00",
            "received_at": "2026-12-10T22:30:00+06:00", "type": "CARD_TXN", "customer": cust,
            "account_id": "A-100", "amount": 80, "card_id": "CARD-1",
            "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"}, "entry_mode": "POS",
        },
        make_transfer(seq=11, ts="2026-12-10T22:32:00+06:00", account_id="A-100", amount=15000, cp_account_id="X-1", device_id="D-1", first_seen=None, memo="tr memo"),
    ]

    # Evaluate on TRANSFER at 22:35:00 (with device D-1, cp X-1)
    cur_tr = make_transfer(seq=12, ts="2026-12-10T22:35:00+06:00", account_id="A-100", amount=2000, cp_account_id="X-1", device_id="D-1")
    ct = _ctx(cur_tr, hist)
    assert ct.get("f.mins_since_sim_swap") == 35
    assert ct.get("f.mins_since_device_change") == 30
    assert ct.get("f.new_device") == "D-1"
    assert ct.get("f.mins_since_reset") == 25
    assert ct.get("f.last_reset_method") == "CALL_CENTER"
    assert ct.get("f.mins_since_fail") == 20
    assert ct.get("f.mins_since_login") == 15
    assert ct.get("f.mins_since_out") == 3
    assert ct.get("f.failed_25m") == 1
    assert ct.get("f.failed_logins_20m") == 1
    assert ct.get("f.failed_logins_30m") == 1
    assert ct.get("f.failed_logins_45m") == 1
    assert ct.get("f.failed_logins_60m") == 1
    assert ct.get("f.dev_fail_30m") == 1
    assert ct.get("f.dev_people_60m") == 2  # C-100 and C-OTHER on D-1
    assert ct.get("f.devices_60m") == 2     # D-1 and D-2 for C-100
    assert ct.get("f.dev_big_60m") == 1     # seq 11 TRANSFER 15000 on D-1 (seq 9 MFS has no device_id)
    assert ct.get("f.bills_20m") == 1
    assert ct.get("f.cashouts_10m") == 1
    assert ct.get("f.cash_count_60m") == 1
    assert ct.get("f.cash_max_45m") == 12000
    assert ct.get("f.agents_90m") == 1      # AG-1 from earlier MFS_CASHOUT; cur_tr is TRANSFER so cur does not qualify
    assert ct.get("f.tr_max_60m") == 15000
    assert ct.get("f.out_new_sum_90m") == 15000
    assert ct.get("f.out_count_10m") == 4
    assert ct.get("f.out_count_15m") == 4
    assert ct.get("f.out_count_20m") == 4
    assert ct.get("f.out_count_25m") == 4
    assert ct.get("f.out_count_30m") == 4
    assert ct.get("f.out_cnt_60m") == 4
    assert ct.get("f.out_sum_15m") == 27580
    assert ct.get("f.out_sum_30m") == 27580
    assert ct.get("f.out_sum_60m") == 27580
    assert ct.get("f.out_sum_90m") == 27580
    assert ct.get("f.out_sum_30m_inc") == 29580
    assert ct.get("f.last_memo") == "tr memo"
    assert ct.get("f.last_out_memo") == "tr memo"
    assert ct.get("f.cust_amt_60m") == 15000
    assert ct.get("f.payers_60m") == 1
    assert ct.get("f.senders_15m") == 1
    assert ct.get("f.cp_senders_30m") == 1
    assert ct.get("f.senders_to_cp_60m") == 1

    # Evaluate card features on CARD_TXN at 22:36:00 (amount 200)
    cur_card = {
        "session_id": "S-1", "seq": 13, "ts": "2026-12-10T22:36:00+06:00",
        "received_at": "2026-12-10T22:36:00+06:00", "type": "CARD_TXN", "customer": cust,
        "account_id": "A-100", "amount": 200, "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"}, "entry_mode": "POS",
    }
    cc = _ctx(cur_card, hist)
    assert cc.get("f.card_cnt_5m") == 0     # seq 10 was 6m ago
    assert cc.get("f.card_count_10m") == 1
    assert cc.get("f.card_txn_15m") == 1
    assert cc.get("f.card_30m") == 1
    assert cc.get("f.small_card_10m") == 1
    assert cc.get("f.card_max_30m") == 80
    assert cc.get("f.card_max_120m") == 200  # current counts!

    # Evaluate f.agents_90m on MFS_CASHOUT with new agent AG-2 -> current ALSO counts (2)
    cur_mfs = {
        "session_id": "S-1", "seq": 14, "ts": "2026-12-10T22:37:00+06:00",
        "received_at": "2026-12-10T22:37:00+06:00", "type": "MFS_CASHOUT", "customer": cust,
        "account_id": "A-100", "amount": 500, "agent_id": "AG-2", "geo": "Dhaka",
    }
    cm = _ctx(cur_mfs, hist)
    assert cm.get("f.agents_90m") == 2


def test_unlisted_fields_ignored_per_event_type():
    cust = {**DEFAULT_CUSTOMER}
    # Unlisted decoy fields matching another event's schema must be ignored per §7.2
    hist = [
        {**make_login(seq=2, ts="2026-12-10T22:05:00+06:00", success=True), "amount": 50000, "merchant": {"category": "LUXURY"}},
        make_transfer(seq=3, ts="2026-12-10T22:08:00+06:00", account_id="A-100", amount=1500, cp_account_id="X-1"),
    ]
    cur_card = {
        "session_id": "S-1",
        "seq": 4,
        "ts": "2026-12-10T22:10:00+06:00",
        "received_at": "2026-12-10T22:10:00+06:00",
        "type": "CARD_TXN",
        "customer": cust,
        "account_id": "A-100",
        "amount": 500,
        "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        "entry_mode": "POS",
        "geo": "Dhaka",          # CARD_TXN does not carry geo -> must be ignored!
        "memo": "decoy memo",    # CARD_TXN does not carry memo -> must be ignored!
    }
    cc = _ctx(cur_card, hist)
    assert cc.get("txn.geo_is_home") is None
    assert cc.get("event.geo") is None
    assert cc.get("event.memo") is None
    # Unlisted integer "amount": 50000 on LOGIN seq 2 must be ignored in f.cust_amt_60m -> only transfer 1500 counted
    assert cc.get("f.cust_amt_60m") == 1500

    cur_tr = {
        **make_transfer(seq=5, ts="2026-12-10T22:12:00+06:00", account_id="A-100", amount=1000, cp_account_id="X-2"),
        "merchant": {"category": "GROCERY"},  # TRANSFER has no merchant -> must be ignored!
    }
    ct = _ctx(cur_tr, hist)
    assert ct.get("event.merchant.category") is None

