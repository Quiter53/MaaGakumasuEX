"""Overflow collection completes on verified inventory coverage, not thumb estimates."""
import sys
from types import SimpleNamespace as NS
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'agent'))
from custom.drink_overflow import View, Bottle, RetryOverflow, OverflowPicker, UnclearAlignment, handle_overflow


class CloudPicker(OverflowPicker):
    """Two received + four owned rows; the cloud scrollbar retains a phantom tail.

    The owned heading moves from y=645 to 315 after a real 330 px scroll,
    matching the supplied log. Further drags cannot advance the actual list.
    """
    def __init__(self, selected=(2, 3, 4, 5), maximum=344):
        self.data = [NS(id=key, position=y, selected=i in selected)
                     for i, (key,y) in enumerate(zip(['T','N','T','T','X','Y'],[420,550,766,897,1045,1220]))]
        self.offset, self.maximum = 0, maximum
        self.real_bottom, self.limit = True, 4
        self.scrolls, self.clicks, self.closed = [], [], False
        self.image = np.zeros((1279,720,3),np.uint8)
        self.image[0,0] = 255
        self.confirm_attempts = 0
        self.controller = NS(post_click=Mock(side_effect=self.click),
                             post_screencap=Mock(return_value=NS(wait=lambda:NS(get=lambda:self.image))))
        self.context = NS(tasker=NS(stopping=False,controller=self.controller),run_recognition=self.recognize)

    def recognize(self, name, image):
        if name == 'ProduceKeepDrinkFlag':return NS(hit=not self.closed)
        assert name == 'ProduceDrinkNoButton'
        return NS(hit=True,best_result=NS(box=[300,1140,200,50]))

    def stable(self):
        rows=[Bottle(r.id,r.id,r.position,int(r.position-self.offset),r.selected)
              for r in self.data if 315<=r.position-self.offset<1025]
        return self.image,View(rows,self.offset,self.maximum, self.offset == 0, self.real_bottom and self.offset == 330)

    def top(self):
        self.offset=0
        return self.stable()

    def scroll(self, down):
        self.scrolls.append(down)
        self.offset=330 if down else 0
        return self.stable()

    def headings(self, image, offset):
        return {'new':332.,'owned':678.} if self.offset == 0 else {'owned':678.-self.offset+offset}

    def remaining(self, image):
        return self.limit - sum(r.selected for r in self.data)

    def zero_remaining(self, image):
        return self.remaining(image) == 0

    def click(self,x,y):
        self.clicks.append((x,y))
        if y>1100:
            assert self.zero_remaining(self.image)
            self.closed=True
        else:
            matches=[r for r in self.data if abs(r.position-self.offset-y)<2]
            assert len(matches)==1
            matches[0].selected=not matches[0].selected
        return NS(wait=lambda:None)


def test_cloud_scan_collects_all_six_without_an_extra_clamped_drag():
    picker=CloudPicker()
    rows,_,view=picker.collect()
    assert view.maximum-view.offset == 14  # The old scalar estimate says more.
    assert view.at_bottom  # Actual thumb/track endpoint is independently known.
    assert len(rows)==6 and [r.source for r in rows]==['new','new','owned','owned','owned','owned']
    assert picker.scrolls==[True]
    assert picker.clicks==[]


def test_cloud_selection_and_final_verification_both_finish_with_phantom_tail():
    picker=CloudPicker()
    with patch('custom.drink_overflow.TARGET_NAMES',{'T'}),patch('custom.drink_overflow.time.sleep'):
        assert picker.run()
    assert [i for i,r in enumerate(picker.data) if r.selected]==[0,1,2,3]
    assert picker.closed
    # Collect, deselect, select, final collect: each visits the bottom once.
    assert picker.scrolls==[True]*4
    assert len(picker.clicks)==5


def test_already_correct_selection_submits_without_toggling_any_row():
    picker=CloudPicker(selected=(0,1,2,3))
    with patch('custom.drink_overflow.TARGET_NAMES',{'T'}),patch('custom.drink_overflow.time.sleep'):
        assert picker.run()
    assert picker.closed and len(picker.clicks)==1
    assert picker.scrolls==[True]


def test_three_owned_bottles_still_require_a_verified_bottom():
    picker=CloudPicker(maximum=330)
    picker.data.pop()
    rows,_,view=picker.collect()
    assert view.at_bottom and len(rows)==5
    assert sum(r.source=='owned' for r in rows)==3


def test_stalled_incomplete_scan_cannot_select_or_submit():
    picker=CloudPicker()
    picker.data.pop()
    picker.real_bottom = False
    with pytest.raises(RetryOverflow,match='列表滚动没有推进'):
        picker.collect()
    assert picker.clicks==[]


def test_four_owned_rows_alone_cannot_prove_list_end():
    picker=CloudPicker()
    picker.real_bottom = False
    with pytest.raises(RetryOverflow,match='列表滚动没有推进'):
        picker.collect()
    assert picker.clicks == []


def test_three_slot_capacity_is_read_from_selection_count():
    picker=CloudPicker()
    picker.limit=3
    picker.data=[NS(id=key,position=y,selected=i>0)
                 for i,(key,y) in enumerate(zip(['T','T','X','Y'],[420,766,897,1045]))]
    with patch('custom.drink_overflow.TARGET_NAMES',{'T'}),patch('custom.drink_overflow.time.sleep'):
        assert picker.run()
    assert picker.capacity == 3
    assert [i for i,r in enumerate(picker.data) if r.selected] == [0,1,2]
    assert picker.closed


def test_partial_selection_still_recovers_actual_capacity():
    picker=CloudPicker(selected=(2,3))
    rows,_,_=picker.collect(require_initial=True)
    assert picker.capacity == 4 and sum(row.selected for row in rows) == 2


def test_elastic_thumb_offset_does_not_move_actual_toggle_coordinates():
    class ElasticPicker(CloudPicker):
        def stable(self):
            image, view = super().stable()
            if self.offset:
                view.offset += 60
                for row in view.rows:
                    row.position += 60
            return image, view

    picker=ElasticPicker()
    with patch('custom.drink_overflow.TARGET_NAMES',{'T'}),patch('custom.drink_overflow.time.sleep'):
        assert picker.run()
    assert picker.closed
    assert [i for i,r in enumerate(picker.data) if r.selected]==[0,1,2,3]


def row_view(rows, offset=0):
    return View([Bottle(key,key,y+offset,y,False) for key,y in rows],offset,1000)


def test_one_unique_common_bottle_aligns_without_a_visible_heading():
    before=row_view([('A',400),('B',750)],offset=100)
    after=row_view([('B',400),('C',750)],offset=999)  # Ignore elastic thumb estimates.
    assert OverflowPicker.row_offset(before,after)==450


def test_unique_name_cannot_override_a_conflicting_overlap_row():
    before=row_view([('A',400),('B',700),('C',1000)])
    after=row_view([('B',400),('D',700),('E',1000)])
    with pytest.raises(UnclearAlignment):
        OverflowPicker.row_offset(before,after)


def test_repeated_identical_bottles_with_multiple_translations_are_not_guessed():
    before=row_view([('A',400),('A',600),('A',800),('A',1000)])
    after=row_view([('A',400),('A',600),('A',800),('A',1000)])
    with pytest.raises(UnclearAlignment):
        OverflowPicker.row_offset(before,after)


def test_row_offset_checks_new_rows_against_old_view_too():
    before=row_view([('A',400),('B',750)])
    after=row_view([('B',400),('C',550),('D',750)])
    # B alone suggests350, but C would have existed at900 in the old view.
    with pytest.raises(UnclearAlignment):
        OverflowPicker.row_offset(before,after)


def test_alignment_failure_immediately_uses_current_selection():
    picker=Mock()
    picker.run.side_effect=UnclearAlignment('ambiguous')
    picker.keep_current.return_value=True
    context=NS(tasker=NS(stopping=False,post_stop=Mock()))
    with patch('custom.drink_overflow.OverflowPicker',return_value=picker):
        assert handle_overflow(context)
    picker.run.assert_called_once()
    picker.keep_current.assert_called_once()
    context.tasker.post_stop.assert_not_called()


@pytest.mark.parametrize('texts,expected', [(['あと0個選択'],0), (['あと ２ 個選択'],2),
                                         (['还可选择3个'],3), (['剩余1个选择'],1)])
def test_remaining_selection_is_parsed_after_ocr(texts,expected):
    ctx=NS(tasker=NS(controller=NS()),run_recognition=Mock(return_value=NS(
        hit=True,filtered_results=[NS(text=text) for text in texts])))
    assert OverflowPicker(ctx).remaining(None)==expected


@pytest.mark.parametrize('texts', [[], ['あと0個選択','あと1個選択'], ['あと10個選択'], ['0']])
def test_unknown_or_conflicting_selection_counter_is_rejected(texts):
    ctx=NS(tasker=NS(controller=NS()),run_recognition=Mock(return_value=NS(
        hit=True,filtered_results=[NS(text=text) for text in texts])))
    with pytest.raises(RetryOverflow,match='剩余可选'):
        OverflowPicker(ctx).remaining(None)


def test_repeated_black_vinegar_near_bottom_uses_measured_thumb_travel():
    before=row_view([('vinegar',471),('vinegar',723),('vinegar',975)],offset=200)
    after=row_view([('vinegar',445),('vinegar',697),('vinegar',949)])
    # The requested drag can be 240 px; the clamped list moves only 26 px.
    before.scroll_geometry=(100,500,0,796)
    after.scroll_geometry=(113,513,0,796)
    assert OverflowPicker.row_offset(before,after)==226


@pytest.mark.parametrize('geometry', [(113,550,0,796),(113,513,30,796),(210,610,0,796)])
def test_repeated_bottles_do_not_use_elastic_or_conflicting_scrollbar(geometry):
    before=row_view([('vinegar',471),('vinegar',723),('vinegar',975)],offset=200)
    after=row_view([('vinegar',445),('vinegar',697),('vinegar',949)])
    before.scroll_geometry=(100,500,0,796)
    after.scroll_geometry=geometry
    with pytest.raises(UnclearAlignment):
        OverflowPicker.row_offset(before,after)


def test_failed_overflow_ends_outer_dispatch_instead_of_reentering():
    tasker=NS(stopping=False)
    tasker.post_stop=Mock(side_effect=lambda: setattr(tasker,'stopping',True))
    context=NS(tasker=tasker)
    picker=Mock()
    picker.run.side_effect=UnclearAlignment('duplicate rows')
    picker.keep_current.side_effect=RetryOverflow('button absent')
    attempts=0
    with patch('custom.drink_overflow.OverflowPicker',return_value=picker):
        while not tasker.stopping and attempts<5:
            attempts+=1
            assert handle_overflow(context) is False
    assert attempts==1 and picker.run.call_count==1
    picker.controller.post_click.assert_not_called()


def test_confirm_button_that_does_not_close_page_stops_outer_task():
    class NoClose(CloudPicker):
        def click(self,x,y):
            if y>1100:
                self.clicks.append((x,y))
                return NS(wait=lambda:None)
            return super().click(x,y)
    picker=NoClose()
    picker.context.tasker.post_stop=Mock()
    with patch('custom.drink_overflow.OverflowPicker',return_value=picker), \
            patch('custom.drink_overflow.TARGET_NAMES',{'T'}),patch('custom.drink_overflow.time.sleep'):
        assert handle_overflow(picker.context) is False
    picker.context.tasker.post_stop.assert_called_once()
    assert sum(y>1100 for x,y in picker.clicks)==2


@pytest.mark.parametrize('counter_unknown', [False, True])
def test_unreadable_bottle_or_counter_keeps_existing_ticks_and_confirms(counter_unknown):
    picker=CloudPicker()
    if counter_unknown:
        picker.remaining=Mock(side_effect=RetryOverflow('unreadable counter'))
        picker.zero_remaining=lambda _: True  # Fake game's acceptance, not policy.
    with patch.object(picker,'run',side_effect=RetryOverflow('unreadable bottle')), \
            patch('custom.drink_overflow.OverflowPicker',return_value=picker), \
            patch('custom.drink_overflow.time.sleep'):
        assert handle_overflow(picker.context)
    assert picker.closed and len(picker.clicks)==1 and picker.scrolls==[]
    assert [i for i,r in enumerate(picker.data) if r.selected]==[2,3,4,5]


def test_fallback_fills_vacancies_one_by_one_without_bottle_identification():
    picker=CloudPicker(selected=(2,3))
    def ticks(_):
        return [(r.y,r.selected) for r in picker.stable()[1].rows]
    with patch('custom.drink_overflow.checkboxes',side_effect=ticks), \
            patch('custom.drink_overflow.time.sleep'):
        assert picker.keep_current()
    assert [i for i,r in enumerate(picker.data) if r.selected]==[0,1,2,3]
    assert len(picker.clicks)==3 and picker.closed


def test_fallback_does_not_reclick_a_checkbox_that_did_not_change_counter():
    picker=CloudPicker(selected=(2,3))
    picker.controller.post_click=Mock(return_value=NS(wait=lambda:None))
    with patch('custom.drink_overflow.checkboxes',return_value=[(420,False)]), \
            patch('custom.drink_overflow.time.sleep'),pytest.raises(RetryOverflow,match='未减少'):
        picker.keep_current()
    picker.controller.post_click.assert_called_once_with(630,420)


def test_black_or_single_missing_title_frame_cannot_complete_confirmation():
    picker=CloudPicker()
    picker.controller.post_screencap.return_value=NS(wait=lambda:NS(get=lambda:np.zeros_like(picker.image)))
    with patch('custom.drink_overflow.time.sleep'),pytest.raises(RetryOverflow,match='尚未退出'):
        picker.confirm(picker.image)


def test_stopping_prevents_fallback_input():
    picker=CloudPicker()
    picker.context.tasker.stopping=True
    with pytest.raises(RetryOverflow,match='停止'):
        picker.keep_current()
    assert picker.clicks==[]


def test_disappearing_button_after_first_attempt_cannot_loop_recovery():
    picker=CloudPicker()
    picker.confirm_attempts=1
    picker.confirm=Mock(side_effect=RetryOverflow('button absent'))
    with patch('custom.drink_overflow.time.sleep'):
        assert picker.keep_current() is False
    picker.confirm.assert_called_once()


def test_single_title_miss_is_not_a_successful_exit():
    picker=CloudPicker()
    original=picker.recognize
    seen=iter([True,False,True,True,True,True,True,True,True,True,True])
    def recognize(name,image):
        if name=='ProduceKeepDrinkFlag': return NS(hit=next(seen))
        return original(name,image)
    picker.context.run_recognition=recognize
    with patch('custom.drink_overflow.time.sleep'),pytest.raises(RetryOverflow,match='尚未退出'):
        picker.confirm(picker.image)


@pytest.mark.parametrize('travel', [0, 2, 90])
def test_three_uneven_identical_rows_cannot_invent_a_two_row_jump(travel):
    # Only the last -> first match survives the two-way visibility check.
    # Neither an unchanged thumb nor a 90 px scroll can explain a 513 px jump.
    rows = [('vinegar', 402), ('vinegar', 650), ('vinegar', 915)]
    before = row_view(rows, offset=200)
    after = row_view(rows)
    before.scroll_geometry = (100, 500, 0, 796)
    after.scroll_geometry = (100 + travel // 2, 500 + travel // 2, 0, 796)
    with pytest.raises(UnclearAlignment):
        OverflowPicker.row_offset(before, after)


def test_stationary_duplicates_with_elastic_thumb_are_not_a_new_page():
    rows = [('vinegar', 402), ('vinegar', 650), ('vinegar', 915)]
    before, after = row_view(rows), row_view(rows)
    before.scroll_geometry = (210, 610, 0, 796)
    after.scroll_geometry = (210, 590, 0, 796)
    with pytest.raises(UnclearAlignment):
        OverflowPicker.row_offset(before, after)


def test_three_identical_bottles_keep_ticks_across_the_new_owned_boundary():
    picker = CloudPicker(selected=(1, 2, 3))
    picker.limit = 3
    picker.data = [NS(id="vinegar", position=y, selected=i > 0) for i, y in enumerate((420, 766, 897, 1045))]
    with patch("custom.drink_overflow.TARGET_NAMES", {"vinegar"}), patch("custom.drink_overflow.time.sleep"):
        assert picker.run()
    assert picker.scrolls == [True]
    assert picker.closed and len(picker.clicks) == 1
    assert [row.selected for row in picker.data] == [False, True, True, True]


def test_recovery_can_reach_the_only_free_bottle_below_a_full_first_screen():
    picker = CloudPicker(selected=(0, 1, 2, 3))
    picker.limit = 4
    picker.data[3].selected = False
    def ticks(_):
        return [(row.y, row.selected) for row in picker.stable()[1].rows if picker.offset or row.y < 870]
    def drag(context, start, end):
        picker.scroll(start[1] > end[1])
        return True
    with patch('custom.drink_overflow.checkboxes', side_effect=ticks), patch('custom.scroll.scroll_list', side_effect=drag), \
            patch('custom.drink_overflow.time.sleep'):
        assert picker.keep_current()
    assert picker.closed and len(picker.clicks) == 2
    assert len(picker.scrolls) <= 2
