import re

OLD_SAMPLE_NAMES = (
    'Garden Suite',
    'Family Room',
    'Poolside Villa',
    'Barkada Room',
    'Honeymoon Suite',
    'Executive Cottage',
)

# The only old sample room with an existing request is closest to the ground
# floor.  Keep the reservation and re-point it instead of deleting history.
OLD_SAMPLE_REASSIGN = {'Barkada Room': 'Ground floor'}

REAL_ACCOMMODATIONS = (
    {
        'name': 'Whole Resort',
        'kind': 'Whole Resort',
        'description': 'The whole resort — the entire house. No guest limit if you rent the whole resort.',
        'price': 20000.0,
        'price_unit': 'per booking',
        'capacity': 0,
        'amenities': (
            'Parking, Swimming pool, Gazebo, Videoke, Billiard Table, Table Tennis, '
            'Free Wi-Fi, Kubo, Tables & Chairs, Barbeque Griller, '
            'Water Dispenser - 1 Gallon, Clean Bathroom'
        ),
        'status': 'Available',
        'active': 1,
    },
    {
        'name': 'Ground floor',
        'kind': 'Floor',
        'description': 'Ground floor with two airconditioned family rooms for 18 to 20 guests, a kubo and shared living spaces.',
        'price': 8000.0,
        'price_unit': 'per booking',
        'capacity': 20,
        'amenities': (
            '2 family rooms AC, Kubo - no aircon, '
            '2 CR - with shampoo, conditioner & body wash, Towel not included, '
            'Veranda - with table & chairs, Karaoke, Free wi-fi, Living room, '
            'Dining Area, Refrigerator, Microwave, Rice cooker, cookwares, '
            'Formal kitchen - induction stove, Dirty Kitchen'
        ),
        'status': 'Available',
        'active': 1,
    },
    {
        'name': '2nd floor',
        'kind': 'Floor',
        'description': 'Second floor with two airconditioned family rooms for up to 20 guests, plus living, dining and kitchen areas.',
        'price': 10000.0,
        'price_unit': 'per booking',
        'capacity': 20,
        'amenities': (
            '2 family rooms AC, '
            '2 CR - with shampoo, conditioner & body wash, '
            'Towel not included, table & chairs, Karaoke, Free wi-fi, '
            'Living room, Dining Area, Refrigerator, Microwave, Rice cooker, cookwares, '
            'Formal kitchen - induction stove, Dirty Kitchen'
        ),
        'status': 'Available',
        'active': 1,
    },
)

AMENITY_CHIPS = (
    'Parking', 'Swimming pool', 'Gazebo', 'Videoke', 'Karaoke',
    'Billiard Table', 'Table Tennis', 'Free Wi-Fi', 'Kubo',
    'Tables & Chairs', 'Barbeque Griller', 'Water Dispenser - 1 Gallon',
    'Clean Bathroom', '2 family rooms AC', 'Kubo - no aircon',
    '2 CR - with shampoo, conditioner & body wash', 'Towel not included',
    'Veranda - with table & chairs', 'Living room', 'Dining Area',
    'Refrigerator', 'Microwave', 'Rice cooker', 'Cookwares',
    'Formal kitchen - induction stove', 'Dirty Kitchen',
)


def is_unlimited(capacity):
    """True when an accommodation allows any number of guests."""
    try:
        return int(capacity) <= 0
    except (TypeError, ValueError):
        return False


def capacity_label(capacity):
    """Short guest-facing label used on cards, forms and availability results."""
    if is_unlimited(capacity):
        return 'No guest limit'
    return 'Up to %s guests' % capacity


def amenity_list(value):
    """Split a stored amenity string into a sorted, de-duplicated list."""
    seen, out = set(), []
    for part in re.split(r'[,\n;]', value or ''):
        item = part.strip()
        key = item.lower()
        if item and key != 'owner to configure' and key not in seen:
            seen.add(key)
            out.append(item)
    return sorted(out, key=str.lower)


def upsert(conn, now_text):
    """Insert or refresh the three real options; returns their IDs by name."""
    ids = {}
    for spec in REAL_ACCOMMODATIONS:
        row = conn.execute('SELECT id FROM accommodations WHERE name=?', (spec['name'],)).fetchone()
        values = (spec['kind'], spec['description'], spec['price'], spec['price_unit'],
                  spec['capacity'], spec['amenities'], spec['status'], spec['active'])
        if row:
            conn.execute(
                'UPDATE accommodations SET kind=?,description=?,price=?,price_unit=?,capacity=?,'
                'amenities=?,status=?,active=? WHERE id=?', (*values, row['id']))
            ids[spec['name']] = row['id']
        else:
            cur = conn.execute(
                'INSERT INTO accommodations(name,kind,description,price,price_unit,capacity,'
                'amenities,status,active,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                (spec['name'], *values, now_text))
            ids[spec['name']] = cur.lastrowid
    return ids


def seed_empty(conn, now_text):
    """Seed a brand-new database only; never touches an existing inventory."""
    if conn.execute('SELECT 1 FROM accommodations LIMIT 1').fetchone():
        return {}
    return upsert(conn, now_text)
