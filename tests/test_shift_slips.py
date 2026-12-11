"""当班查簿单的开单口径、取簿派遣、并发重试、晚点修订与连读时延。"""
import threading
import time

from runtime.storage import connect
from tests.setup_case import Scenario

SHIFT = 'SHIFT-12-11'
AT = 2000
WAIT = 60


class ShiftSlipTests(Scenario):
    def setUp(self):
        super().setUp()
        self.call('register-print-table', {'code': 'TABLE-W', 'room': 'west', 'stations': 2, 'opens': 600, 'closes': 1200, 'maintenance': 0, 'specialty': 'card'})
        self.call('register-desk-offer', {'code': 'CARD-A', 'table_code': 'TABLE-R', 'channel': 'public', 'starts': 930, 'duration': 40, 'stock': 2, 'placement': '东窗口 2 时段'})
        self.call('register-desk-offer', {'code': 'CARD-B', 'table_code': 'TABLE-W', 'channel': 'public', 'starts': 930, 'duration': 40, 'stock': 2, 'placement': '西窗口 1 时段'})
        # 甲卡 48 笔：25 笔认准点卡、20 笔倒序疑点、3 笔没点。
        self.load_card('CARD-A', 'VA', valid=25, dirty=20, quiet=3)
        # 乙卡 48 笔：23 笔认准点卡、2 笔倒序疑点、23 笔没点。
        self.load_card('CARD-B', 'VB', valid=23, dirty=2, quiet=23)

    def load_card(self, offer, prefix, valid, dirty, quiet):
        index = 0
        for kind, count in (('valid', valid), ('dirty', dirty), ('quiet', quiet)):
            for _ in range(count):
                index += 1
                seen_at = 1000 + index
                clicked = {'valid': seen_at + 10, 'dirty': seen_at - 10, 'quiet': 0}[kind]
                self.call('register-offer-view', {
                    'code': f'{prefix}-{index:02d}', 'offer': offer, 'anon': f'G5-{prefix}{index:03d}',
                    'seen_at': seen_at, 'clicked_at': clicked, 'consented': 1,
                    'surface': 'night-board', 'batch_key': f'{prefix}-key-{index:02d}',
                })

    def open(self, fetch='CARD-A', role='operator'):
        return self.call('open-shift-slip', {'shift': SHIFT, 'offers': ['CARD-A', 'CARD-B'], 'fetch': fetch, 'at': AT, 'wait': WAIT}, role)

    def get(self, role='viewer'):
        return self.call('get-shift-slip', {'shift': SHIFT}, role)

    def card(self, slip, offer):
        return {line['offer']: line for line in slip['cards']}[offer]

    def errand_count(self):
        with connect(self.path) as conn:
            return conn.execute('SELECT count(*) FROM shift_errands WHERE shift=?', (SHIFT,)).fetchone()[0]

    def test_slip_shows_views_click_bounds_and_renewal(self):
        slip = self.open()
        card_a, card_b = self.card(slip, 'CARD-A'), self.card(slip, 'CARD-B')
        self.assertEqual(card_a['views'], 28)
        self.assertEqual((card_a['clicks_min'], card_a['clicks_max']), (25, 45))
        self.assertEqual(card_a['renewal'], 'qualified')
        self.assertEqual(card_a['doubts'], [f'VA-{i:02d}' for i in range(26, 46)])
        self.assertEqual(card_b['views'], 46)
        self.assertEqual((card_b['clicks_min'], card_b['clicks_max']), (23, 25))
        self.assertEqual(card_b['renewal'], 'pending')
        self.assertEqual(card_b['doubts'], ['VB-24', 'VB-25'])
        self.assertTrue(slip['errand']['dispatched_now'])

    def test_errand_names_ledger_to_fetch_and_doubts_in_the_other(self):
        errand = self.open(fetch='CARD-A')['errand']
        self.assertEqual((errand['fetch_offer'], errand['fetch_table'], errand['fetch_room']), ('CARD-A', 'TABLE-R', 'east'))
        self.assertEqual(errand['deferred'], [{'offer': 'CARD-B', 'room': 'west', 'doubts': ['VB-24', 'VB-25']}])
        self.assertEqual(self.get()['errand']['fetch_room'], 'east')

    def test_retry_does_not_dispatch_again_and_keeps_the_original_place(self):
        first = self.open(fetch='CARD-A')
        second = self.open(fetch='CARD-B', role='admin')
        self.assertFalse(second['errand']['dispatched_now'])
        self.assertEqual(second['errand']['fetch_offer'], first['errand']['fetch_offer'])
        self.assertEqual(second['errand']['fetch_room'], 'east')
        self.assertEqual(self.errand_count(), 1)

    def test_concurrent_clerks_dispatch_a_single_errand(self):
        results, errors = [], []

        def work(fetch, role):
            try:
                results.append(self.open(fetch=fetch, role=role))
            except Exception as error:  # noqa: BLE001 - collect any failure for the assertion
                errors.append(error)

        clerks = [threading.Thread(target=work, args=('CARD-A', 'operator')),
                  threading.Thread(target=work, args=('CARD-B', 'admin'))]
        for clerk in clerks:
            clerk.start()
        for clerk in clerks:
            clerk.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(sum(slip['errand']['dispatched_now'] for slip in results), 1)
        self.assertEqual({slip['errand']['fetch_offer'] for slip in results}, {results[0]['errand']['fetch_offer']})
        self.assertEqual(self.errand_count(), 1)

    def test_late_correction_clears_the_doubt_but_views_stay(self):
        self.open(fetch='CARD-A')
        # 纸簿认定 VA-26 那一点是上一张卡留下的：本卡无点，疑点销掉。
        self.call('revise-offer-view', {'code': 'VA-26', 'if_revision': 1, 'clicked_at': 0})
        card_a = self.card(self.get(), 'CARD-A')
        self.assertNotIn('VA-26', card_a['doubts'])
        self.assertEqual(len(card_a['doubts']), 19)
        self.assertEqual(card_a['views'], 28)
        self.assertEqual((card_a['clicks_min'], card_a['clicks_max']), (25, 44))
        # 纸簿认定 VB-24 那一点确属本卡：补正时刻后乙卡续展定下来。
        self.call('revise-offer-view', {'code': 'VB-24', 'if_revision': 1, 'clicked_at': 1034})
        card_b = self.card(self.get(), 'CARD-B')
        self.assertEqual(card_b['doubts'], ['VB-25'])
        self.assertEqual((card_b['clicks_min'], card_b['clicks_max']), (24, 25))
        self.assertEqual(card_b['renewal'], 'qualified')
        self.assertEqual(card_b['views'], 46)

    def test_forty_reads_mostly_answer_within_eight_milliseconds(self):
        self.open()
        durations = []
        for _ in range(40):
            start = time.perf_counter()
            slip = self.get()
            durations.append(time.perf_counter() - start)
            self.assertEqual(len(slip['cards']), 2)
            self.assertIn(slip['errand']['fetch_room'], ('east', 'west'))
        fast = sum(duration <= 0.008 for duration in durations)
        self.assertGreaterEqual(fast, 38, f'slow reads: {sorted(durations, reverse=True)[:5]}')

    def test_unknown_shift_and_bad_offers_are_rejected(self):
        self.rejected('get-shift-slip', {'shift': SHIFT}, 'unknown_reference')
        self.rejected('open-shift-slip', {'shift': SHIFT, 'offers': ['CARD-A', 'CARD-X'], 'fetch': 'CARD-A', 'at': AT, 'wait': WAIT}, 'unknown_reference')
        self.rejected('open-shift-slip', {'shift': SHIFT, 'offers': ['CARD-A', 'CARD-B'], 'fetch': 'CARD-R', 'at': AT, 'wait': WAIT}, 'business_rule')
        self.rejected('open-shift-slip', {'shift': SHIFT, 'offers': ['CARD-A', 'CARD-A'], 'fetch': 'CARD-A', 'at': AT, 'wait': WAIT}, 'invalid_field')
        self.assertEqual(self.errand_count(), 0)

    def test_viewer_reads_but_cannot_open(self):
        self.rejected('open-shift-slip', {'shift': SHIFT, 'offers': ['CARD-A', 'CARD-B'], 'fetch': 'CARD-A', 'at': AT, 'wait': WAIT}, 'forbidden', 'viewer')
        self.open()
        self.assertEqual(self.get('viewer')['shift'], SHIFT)
