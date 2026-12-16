"""Date and time helpers shared by the routes and templates."""
import datetime
import zoneinfo

# Times are stored in UTC and shown in this zone.
LOCAL_TIMEZONE = zoneinfo.ZoneInfo('America/New_York')

def today():
    """Return today's date in New York."""
    return datetime.datetime.now(LOCAL_TIMEZONE).date()

def format_date(date):
    if not date: 
        return date
    try:
        day = datetime.date.fromisoformat(str(date)[:10])
    except ValueError:
        return date
    return day.strftime('%m-%d-%Y')

def format_short_date(date):
    """Return an ISO date like '2026-12-15' as 'Tue, Dec 15'."""
    day = datetime.date.fromisoformat(date)
    return day.strftime('%a, %b ') + str(day.day)

def format_time(time):
    if not time:
        return time
    try:
        parsed = datetime.time.fromisoformat(str(time))
    except ValueError:
        return time
    return parsed.strftime('%I:%M %p').lstrip('0')

def init(app):
    app.add_template_filter(format_date, 'format_date')
    app.add_template_filter(format_short_date, 'format_short_date')
    app.add_template_filter(format_time, 'format_time')
