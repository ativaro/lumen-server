# Auswahl des lokalen Personenmodells

Entscheidung vom 08.10.2026 nach ausdrücklicher Freigabe zur Modellauswahl:
**dlib ResNet v1**, kombiniert mit dlibs HOG-Gesichtserkennung und dem
**5-Punkte-Landmark-Modell**. Die Integration ist inzwischen in [Entdecken](entdecken.md) umgesetzt und mit
synthetischen Bildern über den echten Modell-/Auftragspfad geprüft. Breitere
Qualitätsmessungen mit verschiedenen Aufnahmen bleiben offen.

## Herkunft und Nutzung

- `dlib_face_recognition_resnet_model_v1.dat.bz2` und
  `shape_predictor_5_face_landmarks.dat.bz2`: Der Autor Davis King erklärt seine
  Modellgewichte als Public Domain. Die konkrete Auswahl und Trainingsherkunft
  stehen im [Original-Modellregister](https://github.com/davisking/dlib-models).
- Die dlib-Bibliothek verwendet die
  [Boost Software License 1.0](https://github.com/davisking/dlib/blob/master/dlib/LICENSE.txt).
- **Nicht** das 68-Punkte-Modell verwenden: dessen Registereintrag nennt eine
  Beschränkung kommerzieller Nutzung durch den Trainingsdatensatz.
- SFace wurde geprüft, aber hier nicht ausgewählt: Das Modellverzeichnis nennt
  Apache-2.0; zu den konkreten Gewichten und Trainingsdaten besteht eine
  [offene Klärungsanfrage](https://github.com/opencv/opencv_zoo/issues/313).

Die Prüfung beschreibt die veröffentlichten Herstellerangaben, keine Zusage
über sämtliche Rechte an historischen Trainingsbildern. Sie ersetzt auch keinen
praktischen Qualitätsnachweis am vorgesehenen Foto-Bestand.

## Anschluss an Pictus und Lumen

Pictus verwendet `buffalo_l` mit 512-dimensionalen ArcFace-Vektoren
(`ai/pictus_ai.py`, `server/internal/ai/ai.go`). dlib liefert 128 Dimensionen.
Alte Vektoren und Schwellenwerte dürfen nicht unverändert übernommen werden.
Insbesondere arbeitet Pictus' Clustering mit normierten Kosinusabständen,
während dlibs Beispielpfad euklidische Distanzen verwendet.

Integrationsvorgaben (aktueller Nachweis in entdecken.md):

1. Gewichtdateien mit unveränderlicher Revision, Größe, SHA-256 und Lizenzbeleg
   in die vorhandene lokale Modellverwaltung aufnehmen; kein stiller Download
   beim Öffnen der Fotoansicht.
2. Kleinen isolierten CPU-Prozess an die bestehende kontrollierbare Lumen-Queue
   anschließen. Lokale Bildverarbeitung, keine externen Gesichts-APIs.
3. Pictus-Personenoberfläche und Korrekturabläufe portieren; Gruppierung an die
   neue Distanzmetrik anpassen und mit echten Positiv-/Negativbeispielen prüfen.
4. Neuberechnung als neue Vorschläge speichern. Bestehende Namen und bestätigte
   Zuordnungen erhalten; Änderungen erst nach Bestätigung übernehmen.
5. Rechteentzug, Abbruch, Wiederholung, falsche Treffer und getrennte private
   Ressourcen- und Kontogrenzen nachweisen. Gesperrter Ordner bleibt ausgeschlossen.
