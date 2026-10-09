"""Pictus taxonomy and precision rule, ported from ai/pictus_ai.py (9c53210)."""

CATEGORIES = {
    "pet": ("Haustiere", "a photo of a pet, like a dog or a cat"),
    "vehicle": ("Fahrzeuge", "a photo of a vehicle, like a car or a motorcycle"),
    "food": ("Essen", "a photo of food, a meal or a dish"),
    "landscape": ("Landschaften", "a photo of a landscape, mountains or nature scenery"),
    "night": ("Nacht", "a photo taken at night with a dark sky"),
    "wedding": ("Hochzeiten", "a photo of a wedding ceremony or a bride and groom"),
    "document": ("Dokumente", "a photo of a document, a book or printed text"),
    "receipt": ("Belege", "a photo of a paper receipt or an invoice"),
    "portrait": ("Porträts", "a portrait photo of a person, head and shoulders"),
    "screenshot": ("Screenshots", "a screenshot of a computer or phone screen"),
}


def select_categories(scores):
    return [
        {"category": key, "confidence": round(float(score), 4)}
        for rank, (key, score) in enumerate(
            sorted(zip(CATEGORIES, scores), key=lambda v: v[1], reverse=True)[:3]
        )
        if score >= 0.18 and not (key == "pet" and rank > 0 and score < 0.20)
    ]
