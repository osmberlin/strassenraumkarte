# Die Straßenraumkarte wurde erneuert!

Die Straßenraumkarte (früher „Neuköllner“ oder „Berliner“ Straßenraumkarte) hat ein großes Update bekommen. Der Kartenstil wurde weiterentwickelt und unter der Haube ist fast alles neu: Statt Overpass und Python basiert die Karte jetzt auf osm2pgsql und einer SQL-/PostGIS-Prozessierung. Das ermöglicht eine deutlich effizientere Datenaufbereitung – und vor allem kann die Karte nun für jeden beliebigen Ort auf der Welt erzeugt werden.

<table>
  <tr>
    <td width="50%"><img src="../examples/example01.jpg" alt="Beispiel der Straßenraumkarte 1"></td>
    <td width="50%"><img src="../examples/example02.jpg" alt="Beispiel der Straßenraumkarte 2"></td>
  </tr>
  <tr>
    <td width="50%"><img src="../examples/example03.jpg" alt="Beispiel der Straßenraumkarte 3"></td>
    <td width="50%"><img src="../examples/example04.jpg" alt="Beispiel der Straßenraumkarte 4"></td>
  </tr>
</table>

## Vorab: Die Straßenraumkarte lebt von Details

Die Straßenraumkarte ist ein Kartenstil für sehr detailliert gemappte Orte: Erfasste Fahrbahnflächen, detaillierte Straßenattribute (Anzahl der Fahrstreifen, `placement`, Abbiegespuren, Fahrspur- und Fahrbahnbreiten etc.), kleinteilige Landnutzung oder Gebäudeteile bereichern OSM und werden mit der Straßenraumkarte gut sichtbar.

Wo Fahrbahnflächen in OSM noch fehlen, leitet die Karte nun generische Flächen aus den `highway`-Attributen ab. Das sieht nicht immer schön aus und ist auch nicht immer korrekt – aber versteht es als Einladung und Anreiz, die Daten vor Ort genauer und vollständiger zu erfassen.

## Ansehen: Straßenraumkarte für Berlin

Für einen großen Teil Berlins gibt es die neue Straßenraumkarte bereits fertig gerendert. Besonders gut funktioniert sie in Stadtteilen mit hohem Mapping-Detailgrad wie Neukölln.

- **Karte für Berlin:** <https://strassenraumkarte.osm-berlin.org>

## Nachmachen: Straßenraumkarte für euren Ort erstellen

Die Datenprozessierung und der Kartenstil sind auf GitHub verfügbar. Ein bisschen technisches Wissen ist zwar für die Einrichtung weiterhin nötig, aber das meiste erledigen die Setup-Skripte. Wenn alles eingerichtet ist, geht das Rendern der Karte am einfachsten über den mitgelieferten Preview-Browser: Ausschnitt auf der Karte aufziehen, einen Geofabrik-Extrakt (`.osm.pbf`) wählen, Rendering starten – und das Ergebnis direkt im Browser ansehen. Ein paar Straßenzüge sind in wenigen Sekunden bis Minuten fertig. Ein Stadtteil oder eine mittelgroße Stadt benötigt auf Mittelklasse-Hardware etwa eine halbe Stunde.

- **Repo auf GitHub:** <https://github.com/osmberlin/strassenraumkarte>

## Ausblick: Vieles ist möglich...

Der Kartenstil arbeitet im Gegensatz zu den meisten anderen OSM-Karten mit rechenintensiven grafischen Effekten wie Texturen und Schatten – trotzdem ist es [möglich](https://github.com/osmberlin/strassenraumkarte/pull/7), die Karte künftig auch als Vector Tiles zu erzeugen. Vektorkacheln würden auch ermöglichen, Kartenelemente interaktiv auszuwählen und mehr über sie zu erfahren. Und auch sonst gibt es noch viel Potenzial für Weiterentwicklungen. Vielerorts sieht die Karte einfach merkwürdig aus (was nicht immer nur an ungenauen OSM-Daten liegt). Und neue Features bieten sich an: Wie wäre es zum Beispiel, wenn man irgendwann in Gebäude, unter Brücken oder in Tunnel „hineinschauen“ könnte – etwa dort, wo es Indoor-Mapping gibt?

---

## Die Karte: Was ist neu?

Der Kartenstil vermittelt nun einen stärkeren **Eindruck räumlicher Tiefe**: Beispielsweise werfen Gebäude Schatten entsprechend ihrer Höhe, und Dachflächen erscheinen dem Licht zu- oder abgewandt – wobei sogar explizit in OSM erfasste Dachfirste und -kanten (`roof:ridge`, `roof:edge`) berücksichtigt werden. Wo es gemappte Bordsteinkanten gibt, lassen ihre kleinen Schatten die Straßen und Wege leicht vertieft erscheinen – und betonen damit auch die Aufteilung des Straßenraums.

<table>
  <tr>
    <td width="50%"><img src="images/img01a.jpg" width="100%" alt=""></td>
    <td width="50%"><img src="images/img01b.jpg" width="100%" alt=""></td>
  </tr>
</table>

Auch **Brücken** heben sich mit einem dezenten Schatten von dem ab, was unter ihnen liegt. Die Karte beachtet nun das `layer`-Konzept von OSM. Brücken, Tunnel und übereinanderliegende **Verkehrsebenen** werden dadurch in der richtigen Reihenfolge zueinander dargestellt.

<table>
  <tr>
    <td width="50%"><img src="images/img02a.jpg" width="100%" alt=""></td>
    <td width="50%"><img src="images/img02b.jpg" width="100%" alt=""></td>
  </tr>
</table>

Es gibt ein **neues flächenhaftes Straßen- und Wegemodell**: Fahrbahnen und Wege werden nun konsequent als Flächen verarbeitet und dargestellt. Dadurch lassen sich Wege realistischer texturieren – passend zum Belag (`surface`) und mit Texturen, die am Wegeverlauf ausgerichtet sind.

<table>
  <tr>
    <td width="50%"><img src="images/img03a.jpg" width="100%" alt=""></td>
    <td width="50%"><img src="images/img03b.jpg" width="100%" alt=""></td>
  </tr>
</table>

Die Erzeugung einiger **Fahrbahnmarkierungen** wurde verbessert, wie bündige Richtungspfeile und zuverlässigere Haltelinien an Kreuzungen (`area:highway` + `junction`) oder organischer am Straßenverlauf ausgerichtete Markierungen wie Zebrastreifen. Markierte Sperrflächen werden passend zu ihrer Art und Ausrichtung dargestellt.

<table>
  <tr>
    <td width="50%"><img src="images/img04a.jpg" width="100%" alt=""></td>
    <td width="50%"><img src="images/img04b.jpg" width="100%" alt=""></td>
  </tr>
</table>

Viele weitere Details wurden ergänzt, etwa schönere **Spielplätze und Spielgeräte** oder entsprechend ihrer Oberflächenfarbe (`colour`/`surface:colour`) eingefärbte **Sportplätze**. **Umlaufsperren** (`barrier=cycle_barrier`) werden je nach Typ und mit passenden Abständen zwischen den Gittern dargestellt.

<table>
  <tr>
    <td width="50%"><img src="images/img05a.jpg" width="100%" alt=""></td>
    <td width="50%"><img src="images/img05b.jpg" width="100%" alt=""></td>
  </tr>
</table>