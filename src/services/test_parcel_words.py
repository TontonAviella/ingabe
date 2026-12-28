"""An answer said of registered parcels: "parcel" in every sentence, and nothing else changed."""

from src.services.parcel_words import of_parcels


def test_every_sentence_says_parcel_and_what_is_no_sentence_of_ours_stays():
    answer = {"id": "plot_problems", "question": "Which plots are bare?", "what": 'Plot 5 and plots 3, 4. "Plot 3" in the lab report is on Plot 7.',
              "overlay": {"kind": "plots", "legend": "Plots", "geojson": {"features": [{"properties": {"label": "Plot 5 · 0.1 ha", "field_name": "Plot of Ana"}}]}},
              "downloads": [{"label": "The plots", "href": "/api/layer/L1/plots.xlsx"}], "sure": ("each plot", 3, None), "photo": {"name": "Plot hill"}}
    assert of_parcels(answer) == {
        "id": "plot_problems", "question": "Which parcels are bare?",
        "what": 'Parcel 5 and parcels 3, 4. "Plot 3" in the lab report is on Parcel 7.',  # a document's own name for its land
        "overlay": {"kind": "plots", "legend": "Parcels", "geojson": {"features": [{"properties": {"label": "Parcel 5 · 0.1 ha", "field_name": "Plot of Ana"}}]}},
        "downloads": [{"label": "The parcels", "href": "/api/layer/L1/plots.xlsx"}], "sure": ["each parcel", 3, None], "photo": {"name": "Plot hill"}}
    assert of_parcels("the plotted line") == "the plotted line"
