"""ndvi_classes: one NDVI scale for map colours, legends and Sage's wording."""

from __future__ import annotations

import pytest

from src.services.ndvi_classes import NDVI_CLASSES, legend, ndvi_class, scale_text, step


@pytest.mark.parametrize("value,key", [
    (-0.3, "bare"), (0.0, "bare"), (0.094, "bare"), (0.099, "sparse"), (0.1, "sparse"), (0.29, "sparse"),
    (0.3, "moderate"), (0.594, "moderate"), (0.5975, "dense"), (0.6, "dense"), (0.95, "dense"),
])
def test_class_boundaries_are_inclusive_lower_bounds_of_the_value_as_it_is_written(value, key):
    assert ndvi_class(value).key == key


def test_the_classes_are_named_in_words_anyone_can_read():
    """"Cropland or moderate vegetation" stood on the map, on a tapped hexagon and in Sage's answers until 2026-12-22."""
    assert [cls.label for cls in NDVI_CLASSES] == ["Bare soil or cloud", "Thin plants", "Green plants", "Thick plants"]


@pytest.mark.parametrize("change, way, sure", [
    (0.0, 0, True), (0.05, 0, True), (-0.05, 0, True), (0.054, 0, True), (0.055, 1, False), (0.07, 1, False), (-0.07, -1, False),
    (0.094, 1, False), (0.096, 1, True), (0.10, 1, True), (-0.10, -1, True), (-0.3, -1, True)])
def test_a_step_is_about_the_same_up_to_0_05_perhaps_a_change_and_one_from_0_10_up_and_down_alike(change, way, sure):
    assert step(change) == (way, sure)


def test_no_value_has_no_class():
    assert ndvi_class(None) is None


def test_zero_is_a_value_not_missing():
    assert ndvi_class(0.0) is not None


def test_legend_and_sage_text_describe_the_same_scale():
    ranges = [item["range"] for item in legend()["items"]]
    assert ranges == ["below 0.1", "0.1-0.3", "0.3-0.6", "0.6 and above"]
    text = scale_text()
    for item in legend()["items"]:
        assert f"{item['range']} = {item['label'].lower()}" in text
