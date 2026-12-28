# Vorlagen für unsere Vorschläge an MapLibre

Stand 24.12.2026, noch nichts gepostet. Reihenfolge und Regeln: [maplibre-upstream.md](maplibre-upstream.md). Live-Vergleich mit Messknopf: [features.html](https://strassenraumkarte-maplibre.netlify.app/features.html).

**So benutzen:** MapLibre will in Issues und Diskussionen [keine generierten Beiträge](https://github.com/maplibre/maplibre/blob/main/AI_POLICY.md), Übersetzen mit Werkzeugen ist erlaubt. Deshalb stehen die Vorlagen auf Deutsch: in eigenen Worten umschreiben, dann übersetzen. Am Ende den KI-Einsatz nennen, zum Beispiel: „Der Code ist mit Claude Opus 5.6 entstanden, ich habe ihn gelesen und getestet.“

**Vor jedem Pull Request offen:**

- Unsere Patches ändern die gebauten Dateien von MapLibre 6.23.0. Ein Pull Request braucht dieselbe Änderung im TypeScript-Code. Nach jeder Änderung der Patches die Bilder neu erzeugen: `bun run features:pictures`.
- Render-Tests: `features:pictures` schreibt nach `vector/out/render-tests/` je Beispiel eine `style.json`. `expected.png` entsteht erst im Repository von MapLibre (`UPDATE=1 npm run test-render`).
- Die Zeiten unten sind Millisekunden pro vollständigem Bild (CPU und GPU, MacBook, 1 Gerätepixel pro CSS-Pixel), erst 6.23.0, dann unsere Version. Die Beispiele sind klein: Unterschiede unter 0,5 ms sind Messrauschen. Für MapLibre zählt `npm run bench-e2e`.

Auf jedem Bild: links MapLibre 6.23.0, rechts unsere Version.

## 1. `symbol-layer-opacity`

Wohin: neues Issue für die Umsetzung in [maplibre-gl-js](https://github.com/maplibre/maplibre-gl-js/issues), mit Verweis auf [style-spec 1651](https://github.com/maplibre/maplibre-style-spec/issues/1651) (angenommen, nennt `symbol`; umgesetzt sind Flächen und Linien). Danach ein Pull Request für die Spec und einer für GL JS.

![](maplibre-progress/16-proposals/symbol-layer-opacity.png)

> Ich möchte `symbol-layer-opacity` umsetzen, wie in style-spec 1651 beschrieben.
>
> **Wozu:** Wir zeichnen Straßenbäume als Icons, die halb durchsichtig sind, damit man die Straße darunter sieht. Mit `icon-opacity` werden Überlappungen dunkler: Eine Baumgruppe sieht aus wie Flecken, und der Betrachter hält das für eine Aussage der Karte. Gewünscht ist eine gleichmäßige Krone.
>
> **Technik:** Derselbe Weg wie bei `fill-layer-opacity`: Der Layer wird deckend in ein Zwischenbild gezeichnet und einmal mit der Deckkraft auf die Karte gelegt. `icon-opacity` und `text-opacity` wirken weiter pro Objekt davor.
>
> **Leistung:** Bei 1 ändert sich nichts, bei 0 wird der Layer übersprungen. Dazwischen kostet er ein Zwischenbild, wie bei Flächen und Linien. In unserem kleinen Beispiel ist kein Unterschied messbar (3,4 und 3,7 ms).
>
> **Nicht enthalten:**
> - Getrennte Werte für Icon und Text: Beide liegen in einem Layer, zwei Layer lösen das schon heute.
> - Werte pro Objekt: Das Zwischenbild gilt für den ganzen Layer, dafür gibt es `icon-opacity`.
> - `circle` und `heatmap`: Wir brauchen sie nicht und haben sie nicht getestet.
>
> **Offen:** Mit Terrain und Globus haben wir nicht getestet.

## 2. Icons zeigen an ihren Rändern das Nachbarbild

Wohin: Pull Request an [maplibre-gl-js](https://github.com/maplibre/maplibre-gl-js/pulls), kein Issue vorhanden. Keine Änderung der Spec.

![](maplibre-progress/16-proposals/icon-edges.png)

> **Fehler:** Mit `canvasContextAttributes: {antialias: true}` erscheinen neben kleinen Icons dünne Linien in fremder Farbe. Im Bild hat das gelbe Icon unten einen blaugrauen Rand: Das ist das blaue Icon, das im Icon-Atlas daneben liegt.
>
> **Wozu:** Je kleiner ein Icon gezeichnet wird, desto stärker fällt es auf. Bei uns hatten Autos und Bäume feine Striche.
>
> **Ursache:** Am Rand kann der Mittelpunkt eines Pixels außerhalb des Icons liegen, obwohl ein Teil des Pixels getroffen ist. Die Texturkoordinate wird dann über den Rand hinaus gerechnet und liest das Nachbarbild.
>
> **Lösung:** Die Koordinaten sind jetzt `centroid`, sie bleiben also innerhalb des Icons. Das betrifft nur die Deklarationen in den Symbol-Shadern.
>
> **Leistung:** kein Unterschied messbar (3,1 und 3,2 ms). Ohne `antialias` bleibt das Bild gleich.
>
> **Nicht getan:** Ein größerer Abstand im Atlas. Er kostet Speicher für alle und reicht bei stark verkleinerten Icons trotzdem nicht.
>
> **Frage:** Die Render-Tests erzeugen die Karte ohne `antialias`. Darf ich dafür eine Option ergänzen?

## 3. `fill-pattern-rotate`

Wohin: Kommentar in [style-spec 2079](https://github.com/maplibre/maplibre-style-spec/issues/2079). Dort wird ein Entwurf gesucht, der die Kachelränder löst.

![](maplibre-progress/16-proposals/fill-pattern-rotate.png)

> Wir haben `fill-pattern-rotate` mit Werten pro Objekt in einem Projekt im Einsatz und können etwas zu den Kachelrändern sagen.
>
> **Wozu:** Pflasterfugen, Ackerreihen und Schraffuren folgen der Richtung der Fläche. Ohne Drehung braucht man ein Bild pro Winkel, bei beliebigen Winkeln geht das gar nicht.
>
> **Das Problem an den Kachelrändern:** Ein ungedrehtes Muster lässt sich pro Achse auf seine Größe kürzen, deshalb passt es über Kacheln hinweg. Gedreht geht das nicht mehr, und für die weltweite Pixelposition reicht die Genauigkeit im Shader nicht. Dreht man um die Ecke der Kachel, entsteht an jedem Rand ein Versatz.
>
> **Unsere Lösung:** Gedreht wird um einen Punkt des Objekts, bei uns die obere linke Ecke. Seine Lage steht als Attribut in den Daten, relativ zu einer Kachel in Zoom 14. So bleiben die Zahlen klein, und alle Kacheln rechnen mit demselben Punkt.
>
> **Leistung:** Eine Drehung im Shader, kein Zwischenbild. Kein Unterschied messbar (2,9 und 3,0 ms).
>
> **Grenzen:**
> - Nur nahtlos für Flächen bis etwa 700 m. Für Straßen und Höfe reicht das, für Wälder nicht.
> - Der Punkt muss in den Daten stehen. Das ist für die Spec zu umständlich.
> - Unser Stil dreht nur Muster mit fester Größe am Boden (Vorschlag 4). Nur das ist gründlich getestet.
>
> **Idee, nicht gebaut:** Der Worker könnte den Versatz pro Objekt und Kachel in doppelter Genauigkeit ausrechnen. Dann bräuchte es weder den Punkt in den Daten noch eine Grenze bei der Größe. Wäre das der bevorzugte Weg?
>
> **Nicht getan:** `line-pattern`, `background-pattern` und Extrusionen.

## 4. Muster mit fester Größe am Boden

Wohin: Kommentar in [style-spec 2079](https://github.com/maplibre/maplibre-style-spec/issues/2079) (dort wird `fill-pattern-scale` genannt), Bezug zu [style-spec 1881](https://github.com/maplibre/maplibre-style-spec/issues/1881).

![](maplibre-progress/16-proposals/fill-pattern-reference-zoom.png)

> Zu `fill-pattern-scale` ein Anwendungsfall: Pflaster, Parkstände und Spielfeldlinien haben eine echte Größe.
>
> **Wozu:** Heute behält ein Muster seine Größe in Pixeln. Beim Hineinzoomen wird der Stein im Vergleich zur Straße immer kleiner und springt bei jeder Zoomstufe. Mit fester Größe am Boden bleibt das Verhältnis, die Karte wirkt ruhiger und die Größe lässt sich ablesen.
>
> **Technik:** Wir haben `fill-pattern-reference-zoom`: Das Bild hat in dieser Zoomstufe seine normale Größe und wächst mit der Karte. Die Überblendung zwischen Zoomstufen entfällt.
>
> **Leistung:** kein Unterschied messbar (2,9 und 2,9 ms).
>
> **Vorschlag:** Unsere Eigenschaft muss es nicht sein. `fill-pattern-scale` pro Objekt zusammen mit einem Ausdruck für Meter pro Pixel kann dasselbe und mehr.
>
> **Grenzen:**
> - Beim Herauszoomen werden Muster sehr klein und flimmern. Wir liefern deshalb ein Bild pro Zoomstufe.
> - Die Größe stimmt in Web Mercator, nicht in echten Metern je nach Breitengrad. Für eine Stadt ist das egal, für die Welt nicht.

## 5. Muster beginnt am Objekt

Wohin: Kommentar in [style-spec 1990](https://github.com/maplibre/maplibre-style-spec/issues/1990). Dort wird nach Anwendungsfällen gefragt.

![](maplibre-progress/16-proposals/fill-pattern-origin.png)

> Ein Anwendungsfall für `fill-pattern-anchor`: wiederholte Muster, die an der Ecke der Fläche beginnen sollen.
>
> **Wozu:** Bei kleinen Flächen wie Parkständen, Sportfeldern oder Schildern fällt auf, wenn das Muster mitten im Bild anfängt. Der Anfang hängt heute vom Kachelraster ab, zwei gleiche Flächen sehen also verschieden aus.
>
> **Technik:** Der Startpunkt kommt pro Objekt aus den Daten, dieselbe Lösung wie bei der Drehung in style-spec 2079. Eine zerschnittene Kachelgeometrie kennt die Ecke des ganzen Objekts nicht mehr.
>
> **Leistung:** kein Unterschied messbar (2,7 und 3,0 ms).
>
> **Nicht getan:** Ein Bild auf die Fläche einpassen (`fill-pattern-fit`). Wir wiederholen nur.

## 6. Dünne Linien

Wohin: neues Issue in [maplibre-gl-js](https://github.com/maplibre/maplibre-gl-js/issues), zuerst nur mit Bildern.

![](maplibre-progress/16-proposals/thin-lines.png)

> **Beobachtung:** Beide Seiten zeigen dieselben durchgezogenen Linien, 0,4 Pixel breit und dreifach vergrößert. Links sehen sie gestrichelt aus, rechts durchgezogen. Das passiert bei allen Linien, die schmaler als ein Pixel sind und leicht schräg verlaufen.
>
> **Wozu:** Feine Linien wie Fahrbahnmarkierungen, Höhenlinien und Fugen sehen gestrichelt aus. Eine gestrichelte Linie bedeutet in Karten aber etwas anderes. Beim Bewegen flimmert es.
>
> **Ursache:** Eine schräge Linie wechselt immer wieder von einer Pixelreihe zur nächsten. Trifft sie eine Reihe genau in der Mitte, wird der Pixel zu dunkel. Liegt sie zwischen zwei Reihen, werden beide Pixel zu hell. So entsteht ein Wechsel aus dunkel und hell.
>
> **Lösung:** Jeder Pixel wird so dunkel, wie die Linie ihn bedeckt. Bei 0,4 Pixel Breite sind das 40 %, egal ob in einem Pixel oder auf zwei verteilt.
>
> **Leistung:** Etwas mehr Rechnung pro Pixel, im Beispiel nicht messbar (2,7 und 2,7 ms). Auf Mobilgeräten nicht gemessen.
>
> **Nachteil:** Fast alle Linien ändern sich leicht, damit auch fast alle Referenzbilder. MapLibre Native sähe dann anders aus.
>
> **Frage:** Wäre das nur für Linien unter einem Pixel denkbar? Dann bliebe alles andere gleich. Gebaut haben wir es für alle Breiten.

## 7. Gruppen von Layern

Wohin: Kommentar in [Diskussion 503](https://github.com/maplibre/maplibre/discussions/503). In [style-spec 1651](https://github.com/maplibre/maplibre-style-spec/issues/1651) wurde dafür ein eigener Entwurf gewünscht.

![](maplibre-progress/16-proposals/layer-group.png)

> Mehrere aufeinanderfolgende Layer teilen sich eine Deckkraft. Unser Stil nutzt das, wir können Erfahrungen beisteuern.
>
> **Wozu:** Ein Haus besteht bei uns aus Schatten, Umriss und Fläche. Macht man jeden Layer einzeln durchsichtig, scheint der eigene Schatten durch das Dach. Als Gruppe verdeckt das Dach erst seinen Schatten, dann wird das Ganze durchsichtig. Auch die Schatten benachbarter Häuser verschmelzen, statt sich zu verdoppeln (im Bild rechts unten in der Ecke am Anbau). In QGIS und in Zeichenprogrammen kennt man das so.
>
> **Technik:** Alle Layer der Gruppe werden in ein gemeinsames Zwischenbild gezeichnet, das einmal mit Deckkraft und Mischmodus auf die Karte kommt.
>
> **Leistung:** Ein Zwischenbild pro Gruppe statt eines pro Layer. Im kleinen Beispiel ist kein Unterschied messbar (3,1 ms ohne jedes Zwischenbild, 3,4 ms mit Gruppe). Die Kosten steigen mit der Zahl der Gruppen, nicht der Layer.
>
> **Grenzen:**
> - Wir steuern es über `metadata`. Das war für uns der kleinste Eingriff und ist kein Vorschlag für die Spec.
> - Keine Gruppen in Gruppen, nicht mit Terrain.
> - Ein Mischmodus eines Mitglieds wirkt in der Gruppe nicht, weil der Hintergrund dort leer ist.
>
> **Frage:** Wie sollte eine Gruppe in der Spec aussehen: als eigener Eintrag mit Liste von Layern, oder als Name, den Layer teilen?

## 8. Weichzeichnen und Schatten für Flächen

Wohin: neuer Vorschlag in [maplibre-style-spec](https://github.com/maplibre/maplibre-style-spec/issues), nur `fill-layer-blur` und `line-layer-blur`. Verwandt: [maplibre-gl-js 1326](https://github.com/maplibre/maplibre-gl-js/issues/1326) (Schatten für Symbole).

![](maplibre-progress/16-proposals/fill-shadow.png)

> **Wozu:** Weiche Schatten heben Gebäude vom Boden ab, ohne eine zusätzliche Linie. Uferlinien und Hervorhebungen brauchen denselben Effekt. Heute geht das nur mit vorbereiteten Bildern oder mehreren durchsichtigen Layern.
>
> **Technik:** Der Layer wird in ein Zwischenbild gezeichnet und dieses weichgezeichnet. Ein Schatten ist dann ein zweiter Layer mit derselben Quelle, dunkel, verschoben und weich. Weil erst der ganze Layer gezeichnet wird, bekommen aneinandergebaute Häuser einen gemeinsamen Schatten.
>
> **Leistung:** Zwischenbild und Weichzeichnen: 3,7 statt 2,9 ms im Beispiel. Das weiche Bild braucht nur halbe Auflösung auf Retina-Displays, das sieht man nicht.
>
> **Bewusst weggelassen:**
> - `fill-shadow-*` in einem Layer: Wir haben es, weil es ein Zwischenbild spart. MapLibre arbeitet an Schatten aus der Lichtquelle, beides nebeneinander wäre verwirrend.
> - Schatten nach innen und die Rechenweise von QGIS: Das braucht nur, wer QGIS genau nachbaut.

## 9. Flüssige Bewegung bei schweren Stilen

Wohin: neue Diskussion in [maplibre](https://github.com/maplibre/maplibre/discussions). Vorher lesen: [maplibre-gl-js 7635](https://github.com/maplibre/maplibre-gl-js/pull/7635) (zwischengespeicherte Layer, geschlossen) und [7640](https://github.com/maplibre/maplibre-gl-js/issues/7640) (Umbau der Grafik).

![](maplibre-progress/16-proposals/progressive-movement.png)

> **Wozu:** Unser Stil hat viele Layer mit Zwischenbildern. Ein Bild dauert auf einem Retina-Display 60 bis 130 ms, beim Verschieben ruckelte die Karte mit 9 bis 20 Bildern pro Sekunde. Eine Karte, die am Finger klebt, ist wichtiger als ein vollständiges Bild während der Bewegung.
>
> **Idee:** Während der Bewegung zeigt die Karte das letzte fertige Bild, verschoben und skaliert, wie Rasterkacheln. Das nächste entsteht nebenher über mehrere Frames, immer nur so viel, wie die GPU in einem Frame schafft. Im Stand ändert sich nichts.
>
> **Leistung (Retina, 1440 × 900):** Kreuzung 20 → 60, dichte Bebauung 9 → 60, Spielplatz 13 → 60 Bilder pro Sekunde, jeweils ohne und mit der Option. Das Beispiel mit 160 Layern: 23 → 61. Ein einzelnes volles Bild dauert dort in beiden Versionen gleich lang (rund 50 ms); der Gewinn kommt allein aus dem Verteilen. Bei einfacher Pixeldichte schafft MapLibre das Beispiel auch ohne die Option mit 60.
>
> **Was man sieht:** Am Rand, der neu ins Bild kommt, fehlen kurz Bäume, Autos und Schatten. Schrift ist während des Zoomens leicht unscharf.
>
> **Nicht enthalten:** Drehen, Neigen, Terrain, Globus, 3D- und eigene Layer. Dort wird gezeichnet wie bisher. Ein verschobenes Bild stimmt nur für die flache Karte.
>
> **Kosten:** Speicher für zwei Bilder, die etwas größer als der Bildschirm sind, und rund 250 Zeilen Code. Für leichte Stile lohnt es sich nicht, deshalb eine Option.
>
> **Frage:** Passt so etwas in die geplante Grafik-Architektur, oder gehört es in ein Plugin?

## 10. `line-cross-fade`

Wohin: vorerst nirgends, geringe Chance. Verwandt: [style-spec 1554](https://github.com/maplibre/maplibre-style-spec/issues/1554) (Kontur von Linien), [style-spec 1360](https://github.com/maplibre/maplibre-style-spec/issues/1360).

![](maplibre-progress/16-proposals/line-cross-fade.png)

> **Wozu:** Der Schatten an einer Bordsteinkante oder Küste ist auf einer Seite kräftig und läuft auf der anderen aus.
>
> **Warum nicht mit vorhandenen Mitteln:** `line-gradient` verläuft entlang der Linie, nicht quer. `line-blur` macht beide Seiten weich.
>
> **Ecken:** Eine Linie besteht aus Stücken, die sich in Ecken überlappen. Bei einem Verlauf addieren sie sich dort zu dunklen Flecken, vor allem beim Herauszoomen. Deshalb zeichnen wir an jeder Stelle nur das nächstgelegene Stück. Den Abstand vergleicht die GPU im Tiefenpuffer, ein Zwischenbild ist nicht nötig. Die Außenseite einer Ecke ist ein Kreisbogen.
>
> **Leistung:** Jede Linie wird zweimal gezeichnet, erst der Abstand, dann die Farbe. Im Beispiel 2,8 statt 2,7 ms, auf unserer Karte nicht messbar.
>
> **Grenzen:** Mit `line-offset` stehen sehr spitze Ecken über. `line-join` wirkt nicht, Ecken sind immer rund. Berühren sich zwei Linien im selben Layer, gewinnt auch dort die nächste. Nicht für gestrichelte Linien, Muster und Verläufe. Ein Wert für den ganzen Layer.

## Nicht vorschlagen

- **Eigene Rechenweise von QGIS beim Weichzeichnen, Muster ohne Glättung, Icons auf ganzen Pixeln:** nötig für den genauen Vergleich mit QGIS, sonst kaum.
- **Kleinere Zwischenbilder:** Der Weg von MapLibre ist schneller, wir nutzen ihn jetzt selbst.
- **Karte kommt nicht zur Ruhe:** mit 6.23.0 nicht mehr nachstellbar.
- **Kantenglättung der Zwischenbilder (Multisampling):** denkbar, aber es fehlt noch ein Beispiel. Es verdoppelt etwa die Zeit pro Layer (160 Layer: 98 statt 48 ms, Retina), deshalb nutzen wir es nur für Flächen ohne Umriss.
