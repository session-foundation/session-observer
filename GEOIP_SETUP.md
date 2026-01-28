# GeoIP Database Setup

The session-observer now displays country flags for service nodes based on their public IP addresses using MaxMind's GeoLite2 database.

## Setup Instructions

### 1. Download GeoLite2 Country Database

You need to download the GeoLite2-Country database from MaxMind:

1. Create a free account at https://www.maxmind.com/en/geolite2/signup
2. Login to your account
3. Navigate to "Download Files" under GeoIP2 / GeoLite2
4. Download the **GeoLite2 Country** database in MaxMind DB binary format
5. Extract the `.mmdb` file from the downloaded archive

### 2. Install the Database

Place the `GeoLite2-Country.mmdb` file in the root directory of the session-observer:

```bash
cp /path/to/GeoLite2-Country.mmdb /path/to/session-observer/GeoLite2-Country.mmdb
```

### 3. Install Python Dependencies

Install the required Python package for GeoIP lookups:

```bash
# Using pip
pip3 install geoip2

# Using apt (Debian/Ubuntu)
sudo apt install python3-geoip2
```

### 4. Restart the Application

Restart the session-observer application to load the GeoIP database:

```bash
# If running with uwsgi-emperor
touch /etc/uwsgi-emperor/vassals/oxen-observer.ini

# If running in debug mode
# Just restart the flask application
```

## Features

- **Active Service Nodes**: Displays country flags in the node list
- **Inactive/Decommissioned Nodes**: Shows flags for decommissioned nodes
- **Awaiting Contributions**: Shows flags for nodes awaiting stake contributions
- **Fallback**: Shows ❓ for nodes without location data or when the database is unavailable

## Database Updates

MaxMind updates the GeoLite2 databases regularly. To keep your location data accurate:

1. Download the latest database from MaxMind (as described above)
2. Replace the existing `GeoLite2-Country.mmdb` file
3. Restart the application

You can automate this with the `geoipupdate` tool provided by MaxMind.

## Notes

- The application will work without the GeoIP database, but will show ❓ for all nodes
- Country detection is based on public IP addresses reported by service nodes
- The GeoLite2 database file should be kept up to date for accurate results
