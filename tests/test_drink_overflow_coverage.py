"""Overflow collection completes on verified inventory coverage, not thumb estimates."""
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'agent'))
from custom.drink_overflow import Bottle, OverflowPicker, RetryOverflow, UnclearAlignment, View, handle_overflow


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
    assert picker.scrolls==[True,True]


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


def test_alignment_retry_restarts_with_shorter_scroll_and_stops_after_success():
    picker=Mock()
    distances=[]
    def run():
        distances.append(picker.scroll_distance)
        if len(distances)==1:raise UnclearAlignment('ambiguous')
        return True
    picker.run.side_effect=run
    with patch('custom.drink_overflow.OverflowPicker',return_value=picker):
        assert handle_overflow(NS())
    assert distances==[480,240]


def test_ambiguous_scroll_recovery_has_three_attempts_and_never_confirms():
    picker=Mock()
    distances=[]
    def run():
        distances.append(picker.scroll_distance)
        raise UnclearAlignment('ambiguous')
    picker.run.side_effect=run
    with patch('custom.drink_overflow.OverflowPicker',return_value=picker):
        assert handle_overflow(NS())
    assert distances==[480,240,120]
    picker.controller.post_click.assert_not_called()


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
