"""当班查簿单：开单冻结亮卡口径，点卡疑点随改正即时核销，取簿一班只派一趟。"""
from runtime.errors import BusinessError
from runtime.records import expect, read, require, rows

from domain import offer_views

TABLE = 'shift_slips'
# 点够 24 次就能续展一周。
RENEWAL_CLICKS = 24
MAX_OFFERS = 8


def slip_row(conn, shift):
    row = conn.execute('SELECT * FROM shift_slips WHERE shift=?', (shift,)).fetchone()
    return dict(row) if row else None


def read_offers(body):
    offers = body.get('offers')
    if not isinstance(offers, list) or not 1 <= len(offers) <= MAX_OFFERS:
        raise BusinessError('offers does not match list', 400, code='invalid_field')
    codes = [read({'offer': item}, 'offer', 'code') for item in offers]
    if len(set(codes)) != len(codes):
        raise BusinessError('offers must not repeat', 400, code='invalid_field')
    return codes


def shift_records(conn, offers, as_of):
    marks = ','.join('?' for _ in offers)
    return rows(conn, f"""SELECT * FROM offer_views WHERE offer IN ({marks})
        AND consented=1 AND withdrawn=0 AND seen_at<=? ORDER BY offer, seen_at, code""",
        (*offers, as_of))


def tally(records, as_of, wait):
    """与 mature-offer-views 同口径：过点卡时限的成熟亮卡才计数，倒序点卡列为疑点。"""
    stats = {}
    for view in records:
        card = stats.setdefault(view['offer'], {'views': 0, 'clicks': 0, 'doubts': []})
        if as_of < view['seen_at'] + wait:
            continue
        clicked = view['clicked_at']
        if clicked and clicked < view['seen_at']:
            card['doubts'].append(view['code'])
            continue
        click = offer_views.observed_click(view, as_of, wait)
        if click is not None and as_of < click + wait:
            continue
        card['views'] += 1
        if click is not None:
            card['clicks'] += 1
    return stats


def renewal(card):
    if card['clicks'] >= RENEWAL_CLICKS:
        return 'qualified'
    if card['clicks'] + len(card['doubts']) < RENEWAL_CLICKS:
        return 'unqualified'
    return 'pending'


def location(conn, offer):
    card = require(conn, 'desk_offers', offer)
    table = require(conn, 'press_tables', card['table_code'])
    return {'table': table['code'], 'room': table['room']}


def document(conn, slip, dispatched_now=False):
    """亮卡次数读开单冻结值；疑点、点卡上下限和续展判定按当前看卡记录实时核销。"""
    cards = rows(conn, 'SELECT offer, views FROM shift_slip_cards WHERE shift=? ORDER BY offer', (slip['shift'],))
    stats = tally(shift_records(conn, [card['offer'] for card in cards], slip['as_of']), slip['as_of'], slip['wait'])
    errand = rows(conn, 'SELECT * FROM shift_errands WHERE shift=?', (slip['shift'],))[0]
    lines, deferred = [], []
    for card in cards:
        live = stats.get(card['offer'], {'views': 0, 'clicks': 0, 'doubts': []})
        lines.append({
            'offer': card['offer'],
            'views': card['views'],
            'clicks_min': live['clicks'],
            'clicks_max': live['clicks'] + len(live['doubts']),
            'renewal': renewal(live),
            'doubts': live['doubts'],
        })
        if card['offer'] != errand['fetch_offer']:
            place = location(conn, card['offer'])
            deferred.append({'offer': card['offer'], 'room': place['room'], 'doubts': live['doubts']})
    return {
        'shift': slip['shift'],
        'status': 'open',
        'as_of': slip['as_of'],
        'wait': slip['wait'],
        'cards': lines,
        'errand': {
            'fetch_offer': errand['fetch_offer'],
            'fetch_table': errand['fetch_table'],
            'fetch_room': errand['fetch_room'],
            'deferred': deferred,
            'dispatched_now': dispatched_now,
        },
    }


def open_slip(conn, body, role):
    expect(body, ('shift', 'offers', 'fetch', 'at', 'wait'))
    shift = read(body, 'shift', 'code')
    as_of = read(body, 'at', 'int:0:10000000')
    wait = read(body, 'wait', 'int:1:10000')
    fetch = read(body, 'fetch', 'code')
    offers = read_offers(body)
    existing = slip_row(conn, shift)
    if existing is not None:
        # 开单重试不重复派人，跑腿的仍去原处。
        return document(conn, existing)
    for offer in offers:
        require(conn, 'desk_offers', offer, live=True)
    if fetch not in offers:
        raise BusinessError('Fetch offer is not among the slip offers')
    stats = tally(shift_records(conn, offers, as_of), as_of, wait)
    conn.execute(
        'INSERT INTO shift_slips(shift, as_of, wait, opened_by) VALUES (?,?,?,?)',
        (shift, as_of, wait, role),
    )
    for offer in offers:
        views = stats.get(offer, {'views': 0})['views']
        conn.execute('INSERT INTO shift_slip_cards(shift, offer, views) VALUES (?,?,?)', (shift, offer, views))
    place = location(conn, fetch)
    conn.execute(
        'INSERT INTO shift_errands(shift, fetch_offer, fetch_table, fetch_room) VALUES (?,?,?,?)',
        (shift, fetch, place['table'], place['room']),
    )
    return document(conn, slip_row(conn, shift), dispatched_now=True)


def current(conn, body, role):
    """按班号读单：两卡的数、续展判定和取簿地点。"""
    expect(body, ('shift',))
    slip = slip_row(conn, read(body, 'shift', 'code'))
    if slip is None:
        raise BusinessError('Unknown shift slip', 404, code='unknown_reference')
    return document(conn, slip)
