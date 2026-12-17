from __future__ import annotations

import unittest
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QMouseEvent, QPainter
from PySide6.QtWidgets import QApplication, QStyle, QStyleFactory

from ui.timeline_widgets import SeekSlider


class SeekSliderReviewRangeTests(unittest.TestCase):
    def test_thumbnail_hover_ends_at_the_vertical_center(self):
        slider=SeekSlider();slider.resize(600,80);slider.setRange(1,100)
        hovered=[];left=[]
        slider.frameHovered.connect(hovered.append);slider.hoverLeft.connect(lambda:left.append(True))
        def move(y):
            event=QMouseEvent(QEvent.Type.MouseMove,QPointF(300,y),
                Qt.MouseButton.NoButton,Qt.MouseButton.NoButton,Qt.KeyboardModifier.NoModifier)
            slider.mouseMoveEvent(event)
        move(0);move(slider.height()//2)
        self.assertEqual(len(hovered),2)
        move(slider.height()//2+1)
        self.assertEqual(len(hovered),2);self.assertEqual(len(left),1)

    def test_frame_ticks_are_round_and_density_adapts_to_available_width(self):
        slider=SeekSlider();slider.resize(1600,70);slider.setRange(1,10000)
        wide=[(frame,text) for frame,text,major in slider.axis_ticks() if text and frame>1]
        self.assertTrue(wide)
        # The font determines how many labels fit. Check a round major step
        # and its multiples independently of the host's DPI and font family.
        step = wide[0][0]
        self.assertIn(str(step).rstrip('0'), ('1', '2', '5'))
        self.assertTrue(all(frame == i*step and text == str(frame) for i,(frame,text) in enumerate(wide,1)))
        width = slider.fontMetrics().horizontalAdvance('10000')
        self.assertGreaterEqual(slider.x_for_frame(2*step)-slider.x_for_frame(step), width)
        slider.resize(300,70)
        narrow=[(frame,text) for frame,text,major in slider.axis_ticks() if text and frame>1]
        self.assertLess(len(narrow),len(wide))

    def test_time_ticks_use_round_seconds_and_honor_pts_mapping(self):
        from media.video_timeline import parse_video_time
        slider=SeekSlider();slider.resize(1200,70);slider.setRange(1,25001)
        slider.set_time_axis(True,lambda frame:(frame-1)/25,lambda seconds:round(seconds*25)+1)
        labels=[(frame,text) for frame,text,major in slider.axis_ticks() if text]
        self.assertGreater(len(labels),2)
        for frame,text in labels:
            self.assertNotIn('.',text)
            self.assertEqual(frame,round(parse_video_time(text)*25)+1)
        image=QImage(1200,70,QImage.Format_ARGB32);image.fill(Qt.transparent)
        painter=QPainter(image);slider.paint_marks(painter,[],[]);painter.end()

    def test_all_band_lines_precede_text_and_point_symbols(self):
        class Recorder(QPainter):
            def drawLine(self,*args):
                events.append('band' if len(args)==2 else 'tick');return super().drawLine(*args)
            def drawText(self,*args):
                events.append('text');return super().drawText(*args)
            def drawPath(self,*args):
                events.append('text');return super().drawPath(*args)
        slider=SeekSlider();slider.resize(600,70);slider.setRange(1,100)
        slider.set_marks(id_ranges=[(20,80)],analysis_start=20,analysis_end=80,capture_frame=50,
            merge_candidates=[(20,80,(20,130,200),'02',(255,255,255))],overlap_ranges=[(20,80)])
        image=QImage(600,70,QImage.Format_ARGB32);image.fill(Qt.transparent);events=[]
        painter=Recorder(image)
        slider.paint_marks(painter,slider.band_layout(),slider.symbol_layout());painter.end()
        self.assertTrue('band' in events and 'text' in events)
        self.assertLess(max(index for index,value in enumerate(events) if value=='band'),events.index('text'))

    def test_yellow_coverage_uses_sixty_percent_alpha_and_compounds_overlaps(self):
        slider=SeekSlider();slider.setRange(1,30)
        slider.set_marks(id_ranges=[(1,8)],id_coverage=[(1,1,1),(2,3,2),(4,8,1)],
            analysis_start=None,analysis_end=None,capture_frame=None)
        self.assertEqual([band.color.alpha() for band in slider.band_layout()],[153,214,153])
        slider.set_marks(id_ranges=[(2,4)],analysis_start=None,analysis_end=None,capture_frame=None)
        self.assertEqual(slider.band_layout()[0].color.alpha(),153)

    def test_find_bands_are_opaque_below_translucent_merge_overlap(self):
        slider=SeekSlider();slider.setRange(1,30)
        slider.set_marks(id_ranges=[],analysis_start=None,analysis_end=None,capture_frame=None,
            merge_candidates=[(2,20,(200,150,100),'2',(40,40,40))],
            target_ranges=[(2,20)],source_ranges=[(3,20)],overlap_ranges=[(3,20)])
        bands=slider.band_layout()
        self.assertEqual(bands[0].label,'2');self.assertEqual(bands[0].color.alpha(),255)
        self.assertEqual([band.color.alpha() for band in bands[-3:]],[170]*3)
        self.assertEqual(bands[-1].color.getRgb()[:3],(255,40,40))
        slider.merge_candidates=[]
        self.assertTrue(all(band.color.alpha()==255 for band in slider.band_layout()))

    def test_id_text_outline_is_simple_background_contrast_in_light_and_dark_themes(self):
        from ui.tables import id_text_outline
        self.assertEqual(id_text_outline(QColor(230,220,180),QColor('white')).red(),0)
        self.assertEqual(id_text_outline(QColor(25,30,40),QColor(35,35,35)).red(),255)
        self.assertIsNone(id_text_outline(QColor('black'),QColor('white')))
        self.assertIsNone(id_text_outline(QColor('white'),QColor('black')))

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_review_ranges_are_kept_separate_from_candidate_ranges(self) -> None:
        slider = SeekSlider()
        candidate = [(1, 3, (80, 160, 220), "1")]
        review = [
            (1, 1, (100, 255, 100)),
            (3, 3, (100, 180, 100)),
        ]

        slider.set_marks(
            id_ranges=[],
            analysis_start=None,
            analysis_end=None,
            capture_frame=None,
            binding_ranges=candidate,
            review_ranges=review,
        )

        self.assertEqual(slider.binding_ranges, candidate)
        self.assertEqual(slider.review_ranges, review)

    def test_clearing_marks_clears_review_ranges(self) -> None:
        slider = SeekSlider()
        slider.set_marks(
            id_ranges=[],
            analysis_start=None,
            analysis_end=None,
            capture_frame=None,
            review_ranges=[(4, 8, (255, 100, 100))],
        )
        slider.set_marks(
            id_ranges=[],
            analysis_start=None,
            analysis_end=None,
            capture_frame=None,
        )

        self.assertEqual(slider.review_ranges, [])

    def test_event_bands_are_translucent_and_selected_outline_tracks_selection(self):
        slider=SeekSlider();slider.resize(600,60);slider.setRange(1,100)
        slider.event_styles={'back':((0,200,0),10),'front':((200,0,0),10)}
        slider.set_marks(id_ranges=[],analysis_start=None,analysis_end=None,capture_frame=None,
            event_ranges=[(10,30,'back'),(20,40,'front')])
        slider.selected_event_ranges={(10,30,'back')}
        bands=slider.band_layout()
        self.assertEqual([b.color.alpha() for b in bands],[179,179])
        self.assertEqual([b.highlighted for b in bands],[True,False])
        image=QImage(600,60,QImage.Format_ARGB32);image.fill(Qt.transparent)
        painter=QPainter(image);slider.paint_marks(painter,bands,[]);painter.end()
        mixed=image.pixelColor(round(slider.x_for_frame(25)),bands[0].y)
        self.assertGreater(mixed.red(),mixed.green())
        slider.selected_event_ranges=set()
        self.assertFalse(any(b.highlighted for b in slider.band_layout()))

    def test_event_ranges_are_kept_as_an_independent_timeline_layer(self) -> None:
        slider = SeekSlider()
        events = [
            (2, 4, "bee_slip"),
            (7, 9, "loss_or_blur"),
        ]

        slider.set_marks(
            id_ranges=[],
            analysis_start=None,
            analysis_end=None,
            capture_frame=None,
            event_ranges=events,
        )

        self.assertEqual(slider.event_ranges, events)


class SeekSliderPickingTests(unittest.TestCase):

    def test_dense_bands_keep_frame_edges_and_group_nearby_id_labels(self):
        self.slider.setRange(1, 100000)
        spans = [(i, i + 3, (40, 210, 80), '271', (120, 100, 180)) for i in range(10000, 12000, 7)]
        self.marks(merge_id_segments=spans)
        bands = self.slider.band_layout()
        self.assertEqual(len(bands), len(spans))
        for band in bands:
            self.assertAlmostEqual(band.x1, (self.slider.x_for_frame(band.first-1)+self.slider.x_for_frame(band.first))/2)
            self.assertAlmostEqual(band.x2, (self.slider.x_for_frame(band.last)+self.slider.x_for_frame(band.last+1))/2)
        self.assertEqual(sum(bool(b.label) for b in bands), 1)
        self.assertTrue(any(b.fragmented for b in bands))
        self.marks(merge_id_segments=spans + [(90000, 91000, *spans[0][2:])])
        self.assertEqual(sum(bool(b.label) for b in self.slider.band_layout()), 2)

    def test_isolated_short_segment_cannot_split_normal_band(self):
        self.slider.setRange(1, 100000)
        style = ((40, 210, 80), '271', (120, 100, 180))
        self.marks(merge_id_segments=[(10, 20000, *style), (20003, 20004, *style), (20007, 50000, *style)])
        self.assertFalse(any(b.fragmented for b in self.slider.band_layout()))

    def test_interleaved_id_labels_group_without_changing_any_range(self):
        self.slider.setRange(1, 10000)
        spans = [(i, i + 1, (40, 210, 80), str(271+i%2), (100, 110, 180)) for i in range(1000, 1220, 5)]
        self.marks(merge_id_segments=spans)
        bands = self.slider.band_layout()
        self.assertEqual([(b.first, b.last) for b in bands], [s[:2] for s in spans])
        self.assertCountEqual([b.label for b in bands if b.label], ['271', '272'])

    def test_small_gap_uses_only_inside_edges_and_overlap_keeps_its_true_width(self):
        self.slider.setRange(1, 10000)
        self.marks(id_ranges=[(1000,1200), (1202,1450)])
        a,b = self.slider.band_layout()
        self.assertGreaterEqual(b.x1-a.x2, 1.99)
        self.assertAlmostEqual(a.x1,(self.slider.x_for_frame(999)+self.slider.x_for_frame(1000))/2)
        self.assertAlmostEqual(b.x2,(self.slider.x_for_frame(1450)+self.slider.x_for_frame(1451))/2)
        self.marks(overlap_ranges=[(1200,1200)])
        band = self.slider.band_layout()[0]
        self.assertAlmostEqual((band.x1+band.x2)/2, self.slider.x_for_frame(1200))
        self.assertLess(band.x2-band.x1, 1.)

    def test_selection_color_contrast_tracks_theme_without_changing_alpha_or_ranges(self):
        from PySide6.QtGui import QPalette
        original=[(10,20,(255,255,255)),(20,30,(0,0,0))]
        for dark in (False,True):
            palette=self.slider.palette();palette.setColor(QPalette.Window,QColor('#202020' if dark else '#ffffff'))
            self.slider.setPalette(palette);self.marks(id_segments=original)
            bands=self.slider.band_layout()
            self.assertEqual([(b.first,b.last,b.width,b.color.alpha()) for b in bands],[(10,20,4,153),(20,30,4,153)])
            for band in bands:
                light=(299*band.color.red()+587*band.color.green()+114*band.color.blue())/1000
                self.assertTrue(light>=100 if dark else light<=201)
        self.assertEqual(self.slider.id_segments,original)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.slider = SeekSlider()
        self.slider.resize(1020, 52)
        self.slider.setRange(1, 1001)
        self.slider.setValue(50)
        self.addCleanup(self.slider.close)
        self.started, self.requested, self.committed = [], [], []
        self.slider.seekStarted.connect(lambda: self.started.append(True))
        self.slider.seekRequested.connect(self.requested.append)
        self.slider.seekCommitted.connect(self.committed.append)

    def marks(self, **kwargs):
        values = dict(id_ranges=[], analysis_start=None, analysis_end=None, capture_frame=None)
        values.update(kwargs)
        self.slider.set_marks(**values)

    def point(self, frame, y):
        return QPointF(self.slider.x_for_frame(frame), y)

    def mouse(self, kind, point):
        button = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseMove else Qt.MouseButton.LeftButton
        buttons = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else Qt.MouseButton.LeftButton
        QApplication.sendEvent(self.slider, QMouseEvent(kind, point, point, button, buttons,
                                                        Qt.KeyboardModifier.NoModifier))

    def click(self, point, release=None):
        self.mouse(QEvent.Type.MouseButtonPress, point)
        self.mouse(QEvent.Type.MouseButtonRelease, point if release is None else release)

    def test_upper_drag_can_leave_track_and_commits_once(self):
        self.mouse(QEvent.Type.MouseButtonPress, self.point(100, 5))
        self.mouse(QEvent.Type.MouseMove, self.point(300, 46))
        self.mouse(QEvent.Type.MouseButtonRelease, self.point(400, 70))
        self.assertEqual(self.requested, [100, 300])
        self.assertEqual(self.committed, [400])
        self.assertEqual(len(self.started), 1)

    def test_lower_mark_release_keeps_press_target(self):
        self.marks(target_ranges=[(100, 200)])
        self.click(self.point(150, 36), self.point(900, 5))
        self.assertEqual(self.requested, [150])
        self.assertEqual(self.committed, [150])
        self.assertEqual(len(self.started), 1)

    def test_lower_whitespace_cannot_start_drag(self):
        self.marks(target_ranges=[(100, 200)])
        self.mouse(QEvent.Type.MouseButtonPress, self.point(700, 36))
        self.mouse(QEvent.Type.MouseMove, self.point(150, 5))
        self.mouse(QEvent.Type.MouseButtonRelease, self.point(150, 5))
        self.assertEqual((self.started, self.requested, self.committed), ([], [], []))
        self.assertEqual(self.slider.value(), 50)

    def test_interval_interior_is_exact_and_endpoint_snap_is_limited(self):
        self.marks(target_ranges=[(100, 200)])
        for frame in (100, 103, 150, 197, 200):
            self.assertEqual(self.slider.mark_frame_at(self.point(frame, 36)), frame)
        self.assertEqual(self.slider.mark_frame_at(self.point(100, 36)-QPointF(48, 0)), 100)
        self.assertIsNone(self.slider.mark_frame_at(self.point(100, 36)-QPointF(48.1, 0)))
        self.assertEqual(self.slider.mark_frame_at(self.point(200, 40)+QPointF(10, 0)), 200)
        self.assertEqual(self.slider.mark_frame_at(self.point(150, 44)), 150)
        self.assertIsNone(self.slider.mark_frame_at(self.point(150, 45)))

    def test_snap_radius_shrinks_with_nearby_target_spacing(self):
        for span in (20, 48, 200):
            with self.subTest(span=span):
                self.marks(target_ranges=[(200, 200+span)])
                width = self.slider.x_for_frame(200+span)-self.slider.x_for_frame(200)
                radius = min(48., max(12., width/2))
                self.assertEqual(self.slider.mark_frame_at(self.point(200,36)-QPointF(radius-.01,0)), 200)
                self.assertIsNone(self.slider.mark_frame_at(self.point(200,36)-QPointF(radius+.01,0)))

    def test_interpolation_square_uses_lower_row_and_exact_press_target(self):
        self.marks(interpolation_anchors=[('A',100),('B',300)], id_ranges=[(50,350)])
        for symbol in self.slider.symbol_layout():
            self.click(QPointF(symbol.bounds.center().x(), self.slider.height()//2), self.point(800,5))
            self.assertEqual(self.committed[-1], symbol.frame)
        self.marks()
        self.assertEqual(self.slider.symbol_layout(), [])

    def test_snap_candidate_density_is_cached_across_horizontal_hover(self):
        self.marks(target_ranges=[(100,300)])
        self.assertEqual(self.slider.mark_frame_at(self.point(100,36)-QPointF(40,0)),100)
        candidates = self.slider._snap_rows[36]
        self.assertEqual(self.slider.mark_frame_at(self.point(300,36)+QPointF(40,0)),300)
        self.assertIs(self.slider._snap_rows[36], candidates)
        self.marks(target_ranges=[(400,500)])
        self.slider.mark_frame_at(self.point(400,36)-QPointF(40,0))
        self.assertIsNot(self.slider._snap_rows[36], candidates)

    def test_short_gap_ties_prefer_current_frame_then_earlier(self):
        self.marks(target_ranges=[(100, 200), (220, 300)])
        self.assertEqual(self.slider.mark_frame_at(self.point(205, 36)), 200)
        self.assertEqual(self.slider.mark_frame_at(self.point(215, 36)), 220)
        self.slider.setValue(300)
        self.assertEqual(self.slider.mark_frame_at(self.point(210, 36)), 220)
        self.slider.setValue(210)
        self.assertEqual(self.slider.mark_frame_at(self.point(210, 36)), 200)

    def test_all_builtin_band_layers_are_pickable(self):
        cases = [
            ('id_ranges', [(100, 200)], 29),
            ('binding_ranges', [(100, 200, (10, 20, 30), 'ID')], 29),
            ('review_ranges', [(100, 200, (10, 20, 30))], 25),
            ('target_ranges', [(100, 200)], 36),
            ('source_ranges', [(100, 200)], 41),
            ('overlap_ranges', [(100, 200)], 46),
            ('match_auto_ranges', [(100, 200)], 36),
            ('match_manual_ranges', [(100, 200)], 41),
            ('match_overlap_ranges', [(100, 200)], 46),
        ]
        for key, values, y in cases:
            with self.subTest(layer=key):
                kwargs = dict(id_ranges=[], analysis_start=None, analysis_end=None, capture_frame=None)
                kwargs[key] = values
                self.slider.set_marks(**kwargs)
                self.assertEqual(self.slider.mark_frame_at(self.point(150, y)), 150)
        for event, y in [('noncaptor_engagement', 36), ('conspecific_interference', 41),
                         ('bee_slip', 36), ('loss_or_blur', 41)]:
            with self.subTest(event=event):
                self.slider.event_styles={event:((30,120,200),y-self.slider.height()//2)}
                self.marks(event_ranges=[(100, 200, event)])
                self.assertEqual(self.slider.mark_frame_at(self.point(150, y)), 150)

    def test_extra_layers_share_draw_order_and_true_frame_bounds(self):
        self.marks(target_ranges=[(100, 300)], source_ranges=[(600, 700)])
        self.slider.set_extra_bands([([(200, 200)], (20, 30, 40), 10),
                                     ([(400, 500)], (0, 0, 0), 15),
                                     ([(450, 460)], (255, 40, 40), 20)])
        self.assertEqual(self.slider.mark_frame_at(self.point(200, 36)), 200)
        self.assertEqual(self.slider.mark_frame_at(self.point(200, 36)+QPointF(.8, 0)), 201)
        self.assertEqual(self.slider.mark_frame_at(self.point(450, 41)), 450)
        self.assertEqual(self.slider.mark_frame_at(self.point(455, 46)), 455)
        self.assertEqual(self.slider.mark_frame_at(self.point(650, 40)), 650)
        self.slider.set_extra_bands([])
        self.assertIsNone(self.slider.mark_frame_at(self.point(450, 46)))

    def test_minimum_display_width_clamps_to_real_single_frame(self):
        self.marks(id_ranges=[(200, 200)])
        band = self.slider.band_layout()[0]
        for x in (band.x1, band.x2, (band.x1+band.x2)/2):
            self.assertEqual(self.slider.mark_frame_at(QPointF(x, band.y)), 200)

    def test_symbols_use_their_drawn_glyph_bounds(self):
        self.slider.set_marks(id_ranges=[], analysis_start=100, analysis_end=300,
                              capture_frame=500, camera_keyframes=[700])
        for symbol in self.slider.symbol_layout():
            with self.subTest(symbol=symbol.text):
                self.assertEqual(self.slider.mark_frame_at(symbol.bounds.center()), symbol.frame)
                self.click(symbol.bounds.center(), self.point(900, 5))
                self.assertEqual(self.committed[-1], symbol.frame)
        camera = self.slider.symbol_layout()[-1]
        snap_y = max(self.slider.track_rect().bottom()+1, camera.bounds.center().y())
        self.assertEqual(self.slider.mark_frame_at(self.point(700, snap_y)+
                                                   QPointF(12, 0)), 700)
        self.assertIsNone(self.slider.mark_frame_at(self.point(700, snap_y)+
                                                    QPointF(49, 0)))

    def test_start_end_can_be_clicked_in_the_lower_marker_row(self):
        self.marks(analysis_start=100, analysis_end=300, capture_frame=500)
        lower_y = self.slider.track_rect().bottom()+1
        for frame in (100, 300):
            with self.subTest(frame=frame):
                self.click(self.point(frame, lower_y), self.point(900, 5))
                self.assertEqual(self.requested[-1], frame)
                self.assertEqual(self.committed[-1], frame)
        self.assertEqual(len(self.started), 2)

    def test_lower_start_end_snap_is_limited_and_upper_track_stays_free(self):
        self.marks(analysis_start=100, analysis_end=300)
        lower_y = self.slider.track_rect().bottom()+1
        for frame, direction in ((100, 1), (300, -1)):
            self.assertEqual(self.slider.mark_frame_at(self.point(frame, lower_y)+QPointF(direction*48, 0)), frame)
            self.assertIsNone(self.slider.mark_frame_at(self.point(frame, lower_y)+QPointF(direction*48.1, 0)))
        upper = self.point(100, self.slider.track_rect().bottom()-1)+QPointF(8, 0)
        self.assertIsNone(self.slider.mark_frame_at(upper))
        self.click(upper)
        self.assertEqual(self.committed, [self.slider.frame_for_x(upper.x())])
        self.assertNotEqual(self.committed[0], 100)

    def test_lower_start_end_preserves_existing_band_and_symbol_hits(self):
        self.marks(analysis_start=100, analysis_end=300, capture_frame=500,
                   camera_keyframes=[700], id_ranges=[(400, 450)], target_ranges=[(200, 250)])
        lower_y = self.slider.track_rect().bottom()+1
        self.assertEqual(self.slider.mark_frame_at(self.point(100, lower_y)), 100)
        self.assertEqual(self.slider.mark_frame_at(self.point(420, lower_y)), 420)
        self.assertEqual(self.slider.mark_frame_at(self.point(390, lower_y)), 400)
        self.assertEqual(self.slider.mark_frame_at(self.point(225, 36)), 225)
        for symbol in self.slider.symbol_layout()[2:]:
            self.assertEqual(self.slider.mark_frame_at(symbol.bounds.center()), symbol.frame)

    def test_lower_start_end_glyphs_win_over_overlapping_bands(self):
        self.marks(analysis_start=100, analysis_end=300, id_ranges=[(50, 350)])
        lower_y = self.slider.track_rect().bottom()+1
        for symbol in self.slider.symbol_layout():
            point = QPointF(symbol.lower_bounds.center().x(), lower_y)
            self.click(point)
            self.assertEqual(self.committed[-1], symbol.frame)
        self.assertEqual(self.slider.mark_frame_at(self.point(200, lower_y)), 200)
        self.assertEqual(self.slider.mark_frame_at(self.point(100, lower_y)+QPointF(10, 0)), 110)
        self.assertEqual(self.slider.mark_frame_at(self.point(300, lower_y)-QPointF(10, 0)), 290)

    def test_lower_start_end_follows_marker_geometry_without_moving_glyphs(self):
        for width, height, size in ((500, 50, 9), (1400, 54, 14)):
            with self.subTest(width=width, height=height, font_size=size):
                self.slider.resize(width, height)
                font = QFont(self.slider.font())
                font.setPointSize(size)
                self.slider.setFont(font)
                self.marks(analysis_start=100, analysis_end=300, capture_frame=500)
                start, end, capture = self.slider.symbol_layout()
                for symbol in (start, end):
                    self.assertEqual(symbol.origins[0].y(), height//2-13)
                    self.assertEqual(self.slider.mark_frame_at(self.point(symbol.frame, height//2)), symbol.frame)
                self.assertEqual(capture.origins[0].y(), height//2)

    def test_hidden_and_out_of_range_marks_do_not_hit(self):
        self.marks(target_ranges=[(-100, -50), (1200, 1400)])
        self.assertEqual(self.slider.band_layout(), [])
        self.assertIsNone(self.slider.mark_frame_at(self.point(150, 36)))
        self.marks(target_ranges=[(100, 200)])
        self.marks()
        self.assertIsNone(self.slider.mark_frame_at(self.point(150, 36)))

    def test_style_resize_and_range_share_native_axis_geometry(self):
        for name in QStyleFactory.keys():
            with self.subTest(style=name):
                self.slider.setStyle(QStyleFactory.create(name))
                for width, height in [(1020, 52), (500, 50), (1400, 54)]:
                    self.slider.resize(width, height)
                    option = self.slider.track_option()
                    self.assertTrue(option.subControls & QStyle.SubControl.SC_SliderGroove)
                    self.assertTrue(option.subControls & QStyle.SubControl.SC_SliderHandle)
                    handle = self.slider.style().subControlRect(QStyle.ComplexControl.CC_Slider, option,
                                                               QStyle.SubControl.SC_SliderHandle, self.slider)
                    self.assertLessEqual(handle.bottom(), self.slider.track_rect().bottom())
                    for frame in (1, 200, 500, 1001):
                        self.assertEqual(self.slider.frame_for_x(self.slider.x_for_frame(frame)), frame)
                    self.slider.grab()  # Exercise native painting and custom marks with each style.
        self.slider.setRange(100, 800)
        self.assertEqual(self.slider.frame_for_x(self.slider.x_for_frame(800)), 800)
        self.assertEqual(self.slider.frame_for_x(self.slider.x_for_frame(100)), 100)

    def test_position_only_refresh_reuses_marks_and_moves_native_handle(self):
        ranges = [(frame, frame+1) for frame in range(1, 20000, 4)]
        self.slider.setRange(1, 20000)
        with patch.object(self.slider, 'paint_marks', wraps=self.slider.paint_marks) as paint:
            self.marks(id_ranges=ranges)
            first = self.slider.grab().toImage()
            for frame in (100, 1000, 10000, 19000):
                self.slider.setValue(frame)
                self.marks(id_ranges=list(ranges))  # Main-window refreshes may pass a new, equal list.
                self.slider.grab()
            self.assertEqual(paint.call_count, 1)
            self.assertNotEqual(first, self.slider.grab().toImage())

    def test_cache_follows_direct_and_in_place_band_changes(self):
        self.marks(id_ranges=[(100, 200)])
        with patch.object(self.slider, 'paint_marks', wraps=self.slider.paint_marks) as paint:
            self.slider.grab()
            self.slider.id_ranges = [(300, 400)]  # Tracking updates this field directly.
            self.slider.grab()
            self.assertIsNone(self.slider.mark_frame_at(self.point(150, 29)))
            self.assertEqual(self.slider.mark_frame_at(self.point(350, 29)), 350)
            self.slider.id_ranges.append((500, 600))
            self.slider.grab()
            self.assertEqual(self.slider.mark_frame_at(self.point(550, 29)), 550)
            self.slider.set_extra_bands([([(700, 800)], (0, 0, 0), 15)])
            self.slider.grab()
            self.assertEqual(self.slider.mark_frame_at(self.point(750, 41)), 750)
            self.assertEqual(paint.call_count, 4)

    def test_cache_follows_direct_camera_marker_updates(self):
        with patch.object(self.slider, 'paint_marks', wraps=self.slider.paint_marks) as paint:
            self.slider.grab()
            self.slider.camera_keyframes = [400]
            self.slider.grab()
            marker = self.slider.symbol_layout()[0]
            self.assertEqual(self.slider.mark_frame_at(marker.bounds.center()), 400)
            self.slider.camera_keyframes.append(700)
            self.slider.grab()
            self.assertEqual([item.frame for item in self.slider.symbol_layout()], [400, 700])
            self.assertEqual(paint.call_count, 3)

    def test_cache_follows_resize_range_and_font_changes(self):
        self.marks(target_ranges=[(100, 200)])
        with patch.object(self.slider, 'paint_marks', wraps=self.slider.paint_marks) as paint:
            self.slider.grab()
            self.slider.resize(500, 52)
            self.slider.grab()
            self.assertEqual(self.slider.mark_frame_at(self.point(150, 36)), 150)
            self.slider.setRange(1, 500)
            self.slider.grab()
            self.assertEqual(self.slider.mark_frame_at(self.point(150, 36)), 150)
            font = QFont(self.slider.font())
            font.setPointSize(14)
            self.slider.setFont(font)
            self.slider.grab()
            self.assertEqual(paint.call_count, 4)


if __name__ == "__main__":
    unittest.main()
