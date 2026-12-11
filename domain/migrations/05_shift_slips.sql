-- 当班查簿单：开单时冻结的亮卡口径与一班一趟的取簿派遣。
CREATE TABLE shift_slips (
    shift TEXT PRIMARY KEY NOT NULL
        CHECK (length(shift) BETWEEN 1 AND 60),
    as_of INTEGER NOT NULL CHECK (as_of BETWEEN 0 AND 10000000),
    wait INTEGER NOT NULL CHECK (wait BETWEEN 1 AND 10000),
    opened_by TEXT NOT NULL
        CHECK (opened_by IN ('admin','operator','viewer')),
    opened_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE shift_slip_cards (
    shift TEXT NOT NULL
        REFERENCES shift_slips(shift),
    offer TEXT NOT NULL
        REFERENCES desk_offers(code),
    views INTEGER NOT NULL CHECK (views >= 0),
    PRIMARY KEY (shift, offer)
);
CREATE TABLE shift_errands (
    shift TEXT PRIMARY KEY NOT NULL
        REFERENCES shift_slips(shift),
    fetch_offer TEXT NOT NULL
        REFERENCES desk_offers(code),
    fetch_table TEXT NOT NULL
        REFERENCES press_tables(code),
    fetch_room TEXT NOT NULL
        CHECK (fetch_room IN ('east', 'west')),
    dispatched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
