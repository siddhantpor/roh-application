import os
import requests

# Geoapify geocoding (works reliably on Render)

GEOAPIFY_API_KEY = os.getenv('GEOAPIFY_API_KEY', '')
GEOAPIFY_URL = 'https://api.geoapify.com/v1/geocode/autocomplete'
BIAS_LAT, BIAS_LON = 40.3573, -74.6672  # Princeton, NJ


def _format_location(result):
    """Extract and format location label from Geoapify result."""
    name = result.get('name', '')
    address_line1 = result.get('address_line1', '')
    address_line2 = result.get('address_line2', '')

    parts = [name, address_line1, address_line2]
    seen, out = set(), []
    for part in parts:
        part = (part or '').strip()
        if part and part not in seen:
            seen.add(part)
            out.append(part)
    return ', '.join(out)


def search(query):
    """Return [{label, lat, lng}] suggestions; coordinates only center the pin-drop map."""
    print(f'[GEOAPIFY] search() called with query={query!r}', flush=True)

    if not GEOAPIFY_API_KEY:
        print('[GEOAPIFY] ERROR: GEOAPIFY_API_KEY not set in environment', flush=True)
        return []

    print(f'[GEOAPIFY] API key is set: {GEOAPIFY_API_KEY[:10]}...', flush=True)

    query = ' '.join(query.split())[:200]
    if len(query) < 3:
        print(f'[GEOAPIFY] Query too short (len={len(query)}), returning []', flush=True)
        return []

    params = {
        'text': query,
        'limit': 6,
        'bias': f'proximity:{BIAS_LON},{BIAS_LAT}',
        'apiKey': GEOAPIFY_API_KEY,
    }
    headers = {'User-Agent': 'roh-application/1.0'}

    print(f'[GEOAPIFY] Making request to {GEOAPIFY_URL}', flush=True)
    print(f'[GEOAPIFY] Params: text={query!r}, bias=proximity:{BIAS_LON},{BIAS_LAT}', flush=True)

    try:
        response = requests.get(GEOAPIFY_URL, params=params, headers=headers, timeout=4)
        print(f'[GEOAPIFY] Response status: {response.status_code}', flush=True)

        response.raise_for_status()
        payload = response.json()
        print(f'[GEOAPIFY] Parsed JSON response', flush=True)

        if not isinstance(payload, dict):
            print(f'[GEOAPIFY] ERROR: Expected dict, got {type(payload).__name__}', flush=True)
            return []

        results_raw = payload.get('features', [])
        print(f'[GEOAPIFY] Got {len(results_raw)} raw results', flush=True)

    except requests.Timeout as e:
        print(f'[GEOAPIFY] TIMEOUT ERROR: {e}', flush=True)
        return []
    except requests.HTTPError as e:
        print(f'[GEOAPIFY] HTTP ERROR: {e}', flush=True)
        try:
            print(f'[GEOAPIFY] Response body: {response.text[:500]}', flush=True)
        except:
            pass
        return []
    except requests.RequestException as e:
        print(f'[GEOAPIFY] REQUEST ERROR: {type(e).__name__}: {e}', flush=True)
        return []
    except ValueError as e:
        print(f'[GEOAPIFY] JSON DECODE ERROR: {e}', flush=True)
        return []

    results = []
    for idx, item in enumerate(results_raw):
        if not isinstance(item, dict):
            print(f'[GEOAPIFY] Skipped result {idx}: not a dict', flush=True)
            continue

        props = item.get('properties', {})
        if not isinstance(props, dict):
            print(f'[GEOAPIFY] Skipped result {idx}: properties not a dict', flush=True)
            continue

        label = _format_location(props)[:300]
        if not label:
            print(f'[GEOAPIFY] Skipped result {idx}: empty label', flush=True)
            continue

        try:
            lat = float(props.get('lat'))
            lng = float(props.get('lon'))
        except (TypeError, ValueError):
            print(f'[GEOAPIFY] Skipped result {idx}: invalid coordinates', flush=True)
            continue

        if all(r['label'] != label for r in results):
            results.append({'label': label, 'lat': lat, 'lng': lng})
            print(f'[GEOAPIFY] Added result: {label!r}', flush=True)

    print(f'[GEOAPIFY] Returning {len(results)} final results', flush=True)
    return results
