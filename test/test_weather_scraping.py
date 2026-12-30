from unittest.mock import Mock

import pytest
from src import weather_scraping


def element(text="", children=None, attributes=None):
    result = Mock()
    result.text = text
    result.find_element.side_effect = lambda by, value: children[value]
    result.find_elements.side_effect = lambda by, value: children[value]
    result.get_attribute.side_effect = lambda name: (attributes or {}).get(name)
    return result


def period(label, temperature="10°"):
    return element(children={
        "mf-moments-row__label": element(label),
        "mf-moments-row__temp": element(temperature),
        "mf-moments-row__icon": element(attributes={"src": "https://example.com/weather.svg"}),
    })


def panel(date, periods):
    return element(children={
        "mf-hero__date": element(date),
        "mf-moments-row__item": periods,
    })


def test_daily_periods_exclude_night_and_now_without_dropping_evening(monkeypatch):
    get_image = Mock(return_value=Mock(content=b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2"><rect width="2" height="2"/></svg>'))
    monkeypatch.setattr(weather_scraping.requests, "get", get_image)
    day = panel("Lundi 14 Décembre", [period(label) for label in
                ["Nuit", "Maintenant", "Matin", "Après-midi", "Soirée"]])

    result = weather_scraping.parse_days_weather([day])

    assert result[0]["day_name"] == "Mon 14"
    assert [entry["period"] for entry in result[0]["periods_weather"]] == ["Morning", "Aftern.", "Evening"]
    assert [entry["temperature"] for entry in result[0]["periods_weather"]] == ["10°"] * 3
    assert result[0]["periods_weather"][0]["image"].getpixel((0, 0)) == (255, 255, 255)
    assert get_image.call_count == 3


def test_day_with_no_remaining_daytime_periods_is_omitted():
    assert weather_scraping.parse_days_weather([
        panel("Samedi 12 Décembre", [period("Maintenant"), period("Nuit")])
    ]) == []


@pytest.mark.parametrize("date, expected", [
    ("LUNDI 14", "Mon 14"),
    ("Dimanche 13 Décembre", "Sun 13"),
    ("  Mardi   1 Janvier  ", "Tue 1"),
])
def test_translates_date_with_or_without_month(date, expected):
    assert weather_scraping.translate_day_name(date) == expected


@pytest.mark.parametrize("initial_mode", ["heures", "jours"])
@pytest.mark.parametrize("dates", [
    [("12", "Samedi 12 Décembre"), ("13", "Dimanche 13 Décembre"), ("14", "Lundi 14 Décembre")],
    [("30", "Mercredi 30 Décembre"), ("31", "Jeudi 31 Décembre"), ("01", "Vendredi 1 Janvier")],
])
def test_scraper_selects_daily_mode_and_reads_three_days(monkeypatch, initial_mode, dates):
    state = {"day": 2, "mode": initial_mode}
    panels = [panel(date, [period("Soirée")]) for _, date in dates]
    toggle = element(attributes={})
    toggle.get_attribute.side_effect = lambda name: str(state["mode"] == "jours").lower()
    toggle.click.side_effect = lambda: state.update(mode="jours")
    cards = []
    for index in range(3):
        card = element(children={"mf-day-carousel__dom": element(attributes={"textContent": dates[index][0]})})
        card.get_attribute.side_effect = lambda name, index=index: str(state["day"] == index).lower()
        card.click.side_effect = lambda index=index: state.update(day=index)
        cards.append(card)

    driver = Mock()
    driver.execute_script.side_effect = lambda script, target: target.click()
    driver.find_elements.side_effect = lambda by, value: cards if value == "mf-day-carousel__card" else []

    def find_element(by, value):
        if value == "mf-jh-switch__label--jours" and state["day"] == 0:
            return toggle
        if value == "mf-atmogramme-panel--jours" and state["mode"] == "jours":
            return panels[state["day"]]
        raise AssertionError(f"Unexpected element: {value}")

    driver.find_element.side_effect = find_element
    parse = Mock(side_effect=lambda days: [{"panel": days[0]}])
    monkeypatch.setattr(weather_scraping, "parse_days_weather", parse)

    assert weather_scraping.scrape_weather(driver) == [{"panel": day} for day in panels]
    assert toggle.click.call_count == (1 if initial_mode == "heures" else 0)
    assert [call.args[0][0] for call in parse.call_args_list] == panels


def test_waits_until_selected_day_forecast_has_updated():
    driver = Mock()
    driver.find_elements.return_value = [element(attributes={"aria-pressed": "true"})]
    driver.find_element.return_value = panel("Samedi 12 Décembre", [period("Soirée")])

    assert weather_scraping._selected_day_panel(driver, 0, "13") is False


def test_zero_padded_carousel_day_matches_unpadded_header():
    driver = Mock()
    driver.find_elements.return_value = [element(attributes={"aria-pressed": "true"})]
    january_first = panel("Vendredi 1 Janvier", [period("Matin")])
    driver.find_element.return_value = january_first

    assert weather_scraping._selected_day_panel(driver, 0, "01") is january_first
