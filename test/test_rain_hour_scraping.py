from datetime import datetime
import os
import pytest
import sys
from unittest.mock import Mock

project_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
sys.path.append(project_dir)

from src import rain_hour_scraping
from src.rain_hour_scraping import parse_rain_labels, parse_scraped_data

def test_rain_labels_are_mapped():
  rain_labels = ['Pluie forte', 'Pas de pluie', 'Pas de pluie', 'Pluie modérée', 'Pluie faible', 'Pluie forte', 'Pas de pluie', 'Pas de pluie', 'Pluie faible']
  assert parse_rain_labels(rain_labels) == [3, 0, 0, 2, 1, 3, 0, 0, 1]

def test_unknown_label_throws_exception():
  rain_labels = ['XXXXXXX', 'Pas de pluie', 'Pas de pluie', 'Pluie modérée', 'Pluie faible', 'Pluie forte', 'Pas de pluie', 'Pas de pluie', 'Pluie faible']
  with pytest.raises(Exception):
    parse_rain_labels(rain_labels)

def test_datetimes_are_associated_to_rain_labels():
  rain_labels = ['Pluie forte', 'Pas de pluie', 'Pas de pluie', 'Pluie modérée', 'Pluie faible', 'Pluie forte', 'Pas de pluie', 'Pas de pluie', 'Pluie faible']
  assert parse_scraped_data("18 : 25", rain_labels) == {
    datetime(1900, 1, 1, 18, 25): 3,
    datetime(1900, 1, 1, 18, 30): 0,
    datetime(1900, 1, 1, 18, 35): 0,
    datetime(1900, 1, 1, 18, 40): 2,
    datetime(1900, 1, 1, 18, 45): 1,
    datetime(1900, 1, 1, 18, 50): 3,
    datetime(1900, 1, 1, 18, 55): 0,
    datetime(1900, 1, 1, 19, 5): 0,
    datetime(1900, 1, 1, 19, 15): 1,
  }

def test_invalid_start_time_format_throws_exception():
  rain_labels = ['Pluie forte', 'Pas de pluie', 'Pas de pluie', 'Pluie modérée', 'Pluie faible', 'Pluie forte', 'Pas de pluie', 'Pas de pluie', 'Pluie faible']
  with pytest.raises(Exception):
    parse_scraped_data("14: 52", rain_labels)


@pytest.mark.parametrize("start, first, last", [
    ("22h25", datetime(1900, 1, 1, 22, 25), datetime(1900, 1, 1, 23, 15)),
    ("23h50", datetime(1900, 1, 1, 23, 50), datetime(1900, 1, 2, 0, 40)),
])
def test_current_time_format_and_midnight_rollover(start, first, last):
    forecast = parse_scraped_data(start, ["Pas de pluie"] * 9)
    assert list(forecast)[0] == first
    assert list(forecast)[-1] == last


@pytest.mark.parametrize("count", [0, 8, 10])
def test_incomplete_or_extra_forecast_points_are_rejected(count):
    with pytest.raises(ValueError, match="9"):
        parse_scraped_data("18 : 25", ["Pas de pluie"] * count)


def test_scraper_reads_current_rain_timeline():
    driver = Mock()
    icons = [Mock() for _ in range(9)]
    for icon in icons:
        icon.get_attribute.return_value = "Pluie faible"
    driver.find_elements.return_value = icons
    driver.find_element.return_value = Mock(text="22h25")

    forecast = rain_hour_scraping.scrape_rain_hour(driver)

    assert len(forecast) == 9
    assert forecast[datetime(1900, 1, 1, 22, 25)] == 1
    driver.find_elements.assert_called_with("css selector", "#hour-rain .hour-rain-segment-icon")
    driver.find_element.assert_called_with("css selector", "#hour-rain .hour-rain-times span")


def test_scraping_failure_logs_underlying_error(monkeypatch, caplog):
    monkeypatch.setattr(rain_hour_scraping, "scrape_rain_labels", Mock(side_effect=RuntimeError("timeline missing")))

    assert rain_hour_scraping.scrape_rain_hour(Mock()) == {"error": True}
    assert "timeline missing" in caplog.text


@pytest.fixture
def rain_widget_class(monkeypatch):
    monkeypatch.syspath_prepend(os.path.join(project_dir, "src"))
    from src.rain_hour_widget import RainHourWidget
    return RainHourWidget


@pytest.mark.parametrize("forecast", [{"error": True}, {}, None])
def test_missing_forecast_renders_unavailable_without_crashing(rain_widget_class, forecast):
    widget = rain_widget_class(forecast)
    pen = Mock()

    assert widget.rains_in_the_hour() is False
    widget.draw(pen)

    assert pen.write.call_args.args[1] == "Rain forecast unavailable"
    assert widget.width() > 0
    assert widget.height() > 0
    pen.draw_picture.assert_not_called()


def test_dry_forecast_is_distinct_from_unavailable(rain_widget_class):
    widget = rain_widget_class({datetime(1900, 1, 1, 22, 25): 0})
    pen = Mock()
    widget.draw(pen)
    assert pen.write.call_args.args[1] == widget.NO_RAIN_LABEL


def test_rainy_forecast_still_draws_icons_and_times(rain_widget_class):
    widget = rain_widget_class({datetime(1900, 1, 1, 22, 25): 1})
    pen = Mock()
    widget.draw(pen)
    pen.draw_picture.assert_called_once()
    assert "22:25" in [call.args[1] for call in pen.write.call_args_list]
