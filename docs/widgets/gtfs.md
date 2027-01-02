# Reuse transit stops across dashboards

In **Widgets → GTFS / GTFS-RT**, open **GTFS Stop Finder**. You can use the same feed for a morning commute and a school run, with different stops on each dashboard.

## Add a feed

1. Choose **Add a feed** and give it a name.
2. Select a preset or enter the agency's static GTFS zip URL. A preset supplies all its own addresses.
3. For custom feeds, optionally add GTFS Realtime protobuf URLs for trip updates, service alerts and vehicle positions. Separate multiple trip updates or vehicle positions URLs with commas.
4. If the agency wants an API key in a request header, open **Request headers** and [enter it there](#send-an-api-key-in-a-header).
5. Choose **Add feed**.

A static feed works on its own and shows scheduled times. A journey planner or a JSON tracking API needs a compatible GTFS feed to work here.

Saved feed addresses stay on the server in the GTFS plugin's data directory. They and any request headers can contain keys, so keep backups private. The **Search without saving** form puts the address in the browser URL. Use it only for public addresses.

### Send an API key in a header

Enter **Request headers** as a JSON object. For example, [Transport for NSW](https://opendata.transport.nsw.gov.au/developers/api-basics) expects:

```json
{"Authorization": "apikey YOUR_KEY"}
```

Its Sydney Trains feed uses these addresses:

| Field | Address |
| --- | --- |
| Static GTFS zip | `https://api.transport.nsw.gov.au/v1/gtfs/schedule/sydneytrains` |
| Trip updates | `https://api.transport.nsw.gov.au/v2/gtfs/realtime/sydneytrains` |
| Service alerts | `https://api.transport.nsw.gov.au/v2/gtfs/alerts/sydneytrains` |
| Vehicle positions | `https://api.transport.nsw.gov.au/v2/gtfs/vehiclepos/sydneytrains` |

Other services use the same header. Each row below goes after `https://api.transport.nsw.gov.au/`:

| Field | Buses | Sydney Ferries |
| --- | --- | --- |
| Static GTFS zip | `v1/gtfs/schedule/buses` | `v1/gtfs/schedule/ferries/sydneyferries` |
| Trip updates | `v1/gtfs/realtime/buses` | `v1/gtfs/realtime/ferries/sydneyferries` |
| Service alerts | `v2/gtfs/alerts/buses` | `v2/gtfs/alerts/ferries` |
| Vehicle positions | `v1/gtfs/vehiclepos/buses` | `v1/gtfs/vehiclepos/ferries/sydneyferries` |

The bus zip covers every operator. For a smaller one, add a contract code from the [API status page](https://opendata.transport.nsw.gov.au/tfnsw-apistatus), such as `/GSBC001`.

The headers go to every address in the feed, so only add addresses you trust with the key. They are not repeated when an address redirects. Use HTTPS addresses to keep the key private in transit.

The form never shows saved headers again. Leave the field blank to keep them, or select **Remove request headers**. If you move an address to a different server, enter them again. Choosing a preset removes them.

Headers belong to saved feeds. A widget set to **Set up in this widget** does not send any.

## Save each stop

Search by ID or by words from the name and description. For example, `Western Fullerton` matches *Fullerton & Western*. If two stops share a name, the agency's description may identify the direction or street corner.

Choose **Inspect**. A station includes its platforms. A platform ID selects a single boarding point.

- Give the stop a unique nickname, such as *Office eastbound*.
- Check the listed destinations before choosing a direction. Agencies define their own direction numbers. **Any direction** works for a one-way stop.
- Enter route names or IDs separated by commas, or leave the field empty for all routes.
- Set your walking time in minutes. The board hides departures you cannot reach. The next-arrival view uses that stop's walking time to show when to leave.

Choose **Save stop**. To make two versions of the same stop, inspect it again and save it under another nickname.

## Choose stops in a widget

In a **GTFS / GTFS-RT** widget, set **Stops** to **Use saved stops**. Select stops from one feed or choose **All saved stops** for that feed. The latter includes new stops as you add them. Use a separate widget for a second feed.

Open a saved stop to change its settings for every widget that uses it. If you remove an individually selected stop, update the selection in those widgets. To delete a feed, remove its saved stops first.

Existing widgets default to **Set up in this widget**. They keep their current URLs and filters. You can switch back to that mode at any time.
