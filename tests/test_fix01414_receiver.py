"""0.14.14: a pen whose place in the USB tree cannot be read the moment it is plugged in (its node
still starts). It goes by its model's stand-in for a moment - and must not leave a second,
nameless pen behind once Windows can say which receiver it is."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from bridge import instances
from bridge.audio import AudioCapture
from bridge.instances import InstanceRegistry, fallback_id

try:
    from .core_fakes import FakeTree
    from . import test_instances as pens
    from .test_bridge import FakeBackend, wait_for
except ImportError:
    from core_fakes import FakeTree
    import test_instances as pens
    from test_bridge import FakeBackend, wait_for

A_HID, A_KBD, B_HID, A_ID, B_ID = pens.A_HID, pens.A_KBD, pens.B_HID, pens.A_ID, pens.B_ID
A_TARGET, B_TARGET = {'id': A_ID, 'parent': pens.A_USB}, {'id': B_ID, 'parent': pens.B_USB}
found, report = pens.found, pens.report
STAND_IN = fallback_id('baseus')


class LateTree(FakeTree):
    """The USB tree, once `ready` (all of it, or these receivers' parts of it)."""
    ready = False

    def __init__(self):
        super().__init__(pens.PARENTS)

    def parent_of(self, instance):
        if self.ready is True or (self.ready and any(part in instance.upper() for part in self.ready)):
            return super().parent_of(instance)
        return None


A_NODES, B_NODES = ('8&701A230', '7&79B523', '8&3B1AC34'), ('8&5F00D1', '7&1C2D3E')


class RegistryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'instances.json'
        self.tree = LateTree()
        self.now = [1000.0]

    def registry(self):
        clock = lambda: self.now[0]
        return InstanceRegistry(self.path, tree=self.tree, clock=clock, monotonic=clock)

    def later(self, ready=True):
        self.tree.ready = ready
        self.now[0] += 2

    def listed(self, registry):
        return [(item['id'], item['label'], item['present']) for item in registry.snapshot()]

    def saved(self):
        return [(item['id'], item['seq']) for item in json.loads(self.path.read_text(encoding='utf-8'))['instances']]

    def test_the_first_key_of_a_pen_just_placed_makes_no_second_pen(self):
        registry = self.registry()
        registry.update_present(found(A_HID, A_KBD))
        registry.battery(STAND_IN, 80)
        self.assertEqual(self.listed(registry), [(STAND_IN, 'BS-OH085', True)])
        self.later()
        self.assertEqual(registry.observe(A_HID.upper()), (A_ID, True))
        self.assertEqual(self.listed(registry), [(A_ID, 'BS-OH085', True)])
        self.assertEqual(self.saved(), [(A_ID, 1)])
        self.assertEqual(registry.primary('baseus'), A_ID, 'its battery reports count')
        self.assertEqual(registry.snapshot()[0]['battery']['percent'], 80)
        self.assertFalse(registry.update_present(found(A_HID, A_KBD)), 'the next scan finds nothing to change')

    def test_a_pen_placed_part_by_part_is_one_pen(self):
        registry = self.registry()
        registry.update_present(found(A_HID, A_KBD))
        self.later(ready=A_NODES[:2])          # its keyboard still starts
        self.assertTrue(registry.update_present(found(A_HID, A_KBD)))
        self.assertEqual(self.listed(registry), [(A_ID, 'BS-OH085', True)])
        self.later()
        registry.update_present(found(A_HID, A_KBD))
        self.assertEqual(self.listed(registry), [(A_ID, 'BS-OH085', True)])
        self.assertEqual(registry.present, {A_ID: {A_HID.upper(), A_KBD.upper()}})

    def test_two_pens_that_shared_the_stand_in_are_two_pens(self):
        registry = self.registry()
        registry.update_present(found(B_HID, A_HID))
        self.assertEqual(self.listed(registry), [(STAND_IN, 'BS-OH085', True)])
        self.later()
        registry.update_present(found(B_HID, A_HID))
        self.assertEqual(self.listed(registry), [(A_ID, 'BS-OH085 #1', True), (B_ID, 'BS-OH085 #2', True)])

    def test_a_known_pen_keeps_its_name_and_number(self):
        for by_key in (True, False):
            with self.subTest(by_key=by_key):
                self.path.unlink(missing_ok=True)
                self.tree.ready = True
                registry = self.registry()
                registry.update_present(found(A_HID))
                registry.rename(A_ID, '我的笔')
                registry.battery(A_ID, 90)
                registry.update_present([])
                self.tree.ready = False
                registry = self.registry()  # the next start
                registry.update_present(found(A_HID))
                self.assertEqual([label for _, label, _ in self.listed(registry)], ['我的笔'], 'even while nobody can tell')
                self.later()
                if by_key:
                    registry.observe(A_HID.upper())
                else:
                    registry.update_present(found(A_HID))
                self.assertEqual(self.listed(registry), [(A_ID, '我的笔', True)])
                self.assertEqual(self.saved(), [(A_ID, 1)])
                self.assertEqual(registry.snapshot()[0]['battery']['percent'], 90)
                self.assertEqual(registry.target(A_ID)['parent'], pens.A_USB)

    def test_of_two_known_pens_no_third_is_left(self):
        for by_key in (True, False):
            with self.subTest(by_key=by_key):
                self.path.unlink(missing_ok=True)
                self.tree.ready = True
                registry = self.registry()
                registry.update_present(found(A_HID, B_HID))
                registry.rename(A_ID, '小明')
                registry.rename(B_ID, '小红')
                registry.update_present([])
                self.tree.ready = False
                registry = self.registry()
                registry.update_present(found(B_HID))
                registry.battery(STAND_IN, 55)
                self.later()
                if by_key:
                    registry.observe(B_HID.upper())
                else:
                    registry.update_present(found(B_HID))
                self.assertEqual(self.listed(registry), [(A_ID, '小明', False), (B_ID, '小红', True)])
                self.assertEqual(self.saved(), [(A_ID, 1), (B_ID, 2)])
                self.assertEqual(registry.snapshot()[1]['battery']['percent'], 55, 'reported while it was not placed')

    def test_another_pen_placed_first_is_another_pen(self):
        registry = self.registry()
        registry.update_present(found(A_HID))
        self.later(ready=B_NODES)
        self.assertEqual(registry.observe(B_HID.upper()), (B_ID, True))
        self.assertEqual(self.listed(registry), [(STAND_IN, 'BS-OH085 #1', True), (B_ID, 'BS-OH085 #2', True)])
        self.later()
        registry.observe(A_HID.upper())
        self.assertEqual(self.listed(registry), [(A_ID, 'BS-OH085 #1', True), (B_ID, 'BS-OH085 #2', True)])

    def test_another_pen_placed_first_by_a_scan(self):
        registry = self.registry()
        registry.update_present(found(A_HID))
        self.later(ready=B_NODES)
        registry.update_present(found(A_HID, B_HID))
        self.assertIn((B_ID, 'BS-OH085 #2', True), self.listed(registry))
        self.later()
        registry.update_present(found(A_HID, B_HID))
        self.assertEqual(self.listed(registry), [(A_ID, 'BS-OH085 #1', True), (B_ID, 'BS-OH085 #2', True)])

    def test_a_pair_left_by_an_earlier_version_becomes_one_again(self):
        def write(*items):
            self.path.write_text(json.dumps({'version': 1, 'instances': [
                {'id': rid, 'model': 'baseus', 'seq': seq, 'label': label, 'parent': parent, 'first_seen': 1.0,
                 'last_seen': 2.0, 'last_used': used, 'battery': None} for rid, seq, label, parent, used in items]}), encoding='utf-8')
        self.tree.ready = True
        write((STAND_IN, 1, '我的笔', None, 5.0), (A_ID, 2, None, pens.A_USB, 9.0))
        registry = self.registry()
        registry.update_present(found(A_HID))
        self.assertEqual(self.listed(registry), [(A_ID, '我的笔', True)])
        self.assertEqual(self.saved(), [(A_ID, 1)])
        self.assertEqual(registry.snapshot()[0]['last_used'], 9.0)
        # Two real pens: nobody can say whose the third was. Nameless, it goes; a name is kept.
        for label, left in ((None, [A_ID, B_ID]), ('备用', [A_ID, B_ID, STAND_IN])):
            with self.subTest(label=label):
                write((A_ID, 1, None, pens.A_USB, 5.0), (B_ID, 2, None, pens.B_USB, 6.0), (STAND_IN, 3, label, None, None))
                registry = self.registry()
                registry.update_present(found(A_HID, B_HID))
                self.assertEqual([rid for rid, _, _ in self.listed(registry)], left)

    def test_a_pen_that_records_stays_the_same_pen_until_it_has_finished(self):
        registry = self.registry()
        registry.update_present(found(A_HID))
        registry.set_active(STAND_IN, used=True)
        registry.set_latched(STAND_IN, True)
        self.later()
        self.assertEqual(registry.observe(A_HID.upper()), (STAND_IN, False), 'its own key must end its recording')
        self.assertEqual(registry.resolve(A_HID), STAND_IN)
        registry.update_present(found(A_HID))
        self.assertEqual(self.listed(registry), [(STAND_IN, 'BS-OH085', True)])
        self.assertTrue(registry.snapshot()[0]['active'])
        # Another pen joins meanwhile: that is another pen, and this one's keys are still its own.
        registry.update_present(found(A_HID, B_HID))
        self.assertEqual(self.listed(registry), [(STAND_IN, 'BS-OH085 #1', True), (B_ID, 'BS-OH085 #2', True)])
        self.assertEqual(registry.resolve(A_HID), STAND_IN)
        self.assertEqual(registry.resolve(B_HID), B_ID)
        registry.update_present(found(A_HID))
        registry.set_active(None)
        registry.observe(A_HID.upper())
        self.assertEqual(self.listed(registry)[0], (A_ID, 'BS-OH085 #1', True))
        self.assertEqual((registry.snapshot()[0]['latched'], registry.latched), (True, {A_ID}))
        self.assertEqual(registry.snapshot()[0]['last_used'], 1000.0)

    def test_a_tree_that_can_never_be_read_changes_nothing(self):
        registry = self.registry()
        registry.update_present(found(A_HID, A_KBD))
        for _ in range(3):
            self.now[0] += 30
            self.assertEqual(registry.observe(A_HID.upper()), (STAND_IN, False))
            self.assertFalse(registry.update_present(found(A_HID, A_KBD)))
        self.assertEqual(self.listed(registry), [(STAND_IN, 'BS-OH085', True)])


    def test_an_id_is_followed_to_the_pen_it_was(self):
        registry = self.registry()
        self.assertEqual((registry.follow(STAND_IN), registry.follow(None)), (STAND_IN, None))
        registry.update_present(found(A_HID))
        self.assertEqual(registry.follow(STAND_IN), STAND_IN, 'nobody can tell yet')
        self.later()
        registry.observe(A_HID.upper())
        self.assertEqual((registry.follow(STAND_IN), registry.follow(A_ID)), (A_ID, A_ID))
        # Unplugged, and another one in: the stand-in is that one's now, first unplaced, then placed.
        registry.update_present([])
        self.tree.ready = False
        registry.update_present(found(B_HID))
        self.assertEqual(registry.follow(STAND_IN), STAND_IN)
        self.later()
        registry.update_present(found(B_HID))
        self.assertEqual(registry.follow(STAND_IN), B_ID)


class MicrophoneTests(unittest.TestCase):
    """A microphone opened by name, before its receiver could be told: whose is it?"""

    def capture(self, path, parent=None):
        capture = AudioCapture(lambda pcm: None, lambda message: None, target={'id': STAND_IN, 'parent': parent})
        capture.endpoint = {'index': 0, 'name': '麦克风 (BaseusPresent)', 'path': path}
        return capture

    def test_it_knows_the_receiver_it_belongs_to(self):
        with patch.object(instances, 'default_tree', return_value=FakeTree(pens.PARENTS)):
            capture = self.capture(pens.A_MIC)
            self.assertFalse(capture.adopt(B_TARGET), "another pen's: that one is opened instead")
            self.assertFalse(capture.adopt(None))
            self.assertFalse(capture.adopt({'id': STAND_IN, 'parent': None}))
            self.assertIsNone(capture.parent)
            self.assertTrue(capture.adopt(A_TARGET))
            self.assertEqual((capture.target, capture.parent), (A_TARGET, pens.A_USB), 'and is watched as its own from now on')
            self.assertFalse(self.capture(pens.B_MIC, parent=pens.B_USB).adopt(A_TARGET))
            self.assertFalse(self.capture(None).adopt(A_TARGET))
        with patch.object(instances, 'default_tree', return_value=FakeTree()):
            self.assertFalse(self.capture(pens.A_MIC).adopt(A_TARGET), 'still nobody can tell')


class CoreTests(unittest.TestCase):
    """The same moment in the whole core: keys, microphone, battery page."""
    setUp, make, arm = pens.CoreRoutingTests.setUp, pens.CoreRoutingTests.make, pens.CoreRoutingTests.arm
    notices = pens.CoreRoutingTests.notices

    def late(self, *paths):
        """An armed core whose pens could not be placed when they were plugged in; `place()`: now they can."""
        tree, now = LateTree(), [0.0]
        core = self.make(tree)
        core.instances.monotonic = lambda: now[0]
        core._devices_changed(found(*paths))
        self.arm(core)

        def place():
            tree.ready, now[0] = True, now[0] + 5
        return core, place

    def test_its_open_microphone_stays_open_and_keeps_the_first_words(self):
        for whose, opened in ((A_ID, 1), (B_ID, 2)):
            with self.subTest(whose=whose):
                self.capture.adopt = lambda capture, target: target is not None and target['id'] == whose
                self.opened.clear()
                core, place = self.late(A_HID)
                self.assertEqual([c.target for c in self.opened], [{'id': STAND_IN, 'parent': None}])
                place()
                core.on_hid(report(A_HID, 0x76))
                wait_for(lambda: core.controller.phase == 'recording')
                self.assertEqual(len(self.opened), opened, "opened again only when it is another pen's")
                self.assertEqual((core.controller.capture_target, core.controller.session_receiver), (A_TARGET, A_TARGET))
                wait_for(lambda: core.instances.active == A_ID)
                core.controller.command('cancel')
                wait_for(lambda: core.controller.phase == 'idle')
                core.close()

    def test_a_scan_that_places_it_while_idle_leaves_the_microphone_open_too(self):
        self.capture.adopt = lambda capture, target: True
        core, place = self.late(A_HID)
        place()
        core._devices_changed(found(A_HID))
        wait_for(lambda: core.controller.capture_target == A_TARGET)
        self.assertEqual((len(self.opened), self.opened[0].closed), (1, False))

    def test_a_latch_refused_before_it_was_placed_is_its_own_after(self):
        for by_key in (True, False):
            with self.subTest(by_key=by_key):
                self.events.clear()
                core, place = self.late(A_HID)
                core.controller.phase = 'processing'      # the last one is still being recognised
                core.on_hid(report(A_HID, 0x74))          # its microphone is on, and nothing records
                core.on_hid(report(A_HID, 0))
                wait_for(lambda: core.latches)
                self.assertEqual((list(core.latches), core.instances.latched), ([STAND_IN], {STAND_IN}))
                core.controller.phase = 'idle'
                place()
                if not by_key:
                    core._devices_changed(found(A_HID))
                    self.assertEqual((list(core.latches), core.instances.latched), ([A_ID], {A_ID}), 'it still blinks')
                core.on_hid(report(A_HID, 0x75))          # off again
                core.on_hid(report(A_HID, 0))
                wait_for(lambda: [v for k, v in self.events if k == 'latch'])
                self.assertEqual((core.latches, core.instances.latched, core.latch_reminder), ({}, set(), False))
                self.assertEqual([v['kind'] for k, v in self.events if k == 'latch'], ['off'])
                self.assertEqual(self.notices(), [], 'no "start signal lost" hint')
                core.close()

    def test_a_low_battery_is_said_once(self):
        core, place = self.late(A_HID)
        core.on_hid(report(A_HID, 0, battery=15))
        place()
        core.on_hid(report(A_HID, 0, battery=15))
        self.assertEqual([(v['level'], v['instance']) for k, v in self.events if k == 'battery_alert'], [(20, STAND_IN)])

    def test_a_recording_begun_then_is_ended_by_the_same_pen(self):
        tree = LateTree()
        core = self.make(tree)
        now = [0.0]
        core.instances.monotonic = lambda: now[0]
        core._devices_changed(found(A_HID))
        self.arm(core)
        core.on_hid(report(A_HID, 0x76, battery=100))   # ⑥ held: a new charge cycle and a recording begin
        wait_for(lambda: core.controller.phase == 'recording')
        wait_for(lambda: core.instances.active == STAND_IN)
        tree.ready, now[0] = True, 5.0
        core.on_hid(report(A_HID, 0x77, battery=99))    # let go: Windows can tell the receiver by now
        wait_for(lambda: core.controller.phase == 'processing')
        self.backend.incoming.put({'type': 'result', 'text': '好的'})
        wait_for(lambda: core.controller.phase == 'idle' and core.instances.active is None)
        core.on_hid(report(A_HID, 0, battery=98))
        listed = core.snapshot()['instances']
        self.assertEqual([(i['id'], i['label'], i['present']) for i in listed], [(A_ID, 'BS-OH085', True)])
        cycle = core.ledger.data['active']
        self.assertEqual((cycle['last_percent'], cycle.get('pen'), cycle['sessions']), (98, A_ID, 1),
                         'one charge cycle, before and after')
        core.on_hid(report(A_HID, 0x76, battery=98))    # and the next recording is this pen's own
        wait_for(lambda: core.controller.phase == 'recording')
        self.assertEqual(core.controller.capture_target, A_TARGET)
        core.controller.command('cancel')
        wait_for(lambda: core.controller.phase == 'idle')
        time.sleep(.05)


if __name__ == '__main__':
    unittest.main()
