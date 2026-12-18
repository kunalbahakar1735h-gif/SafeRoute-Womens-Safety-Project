# SafeRoute - Women's Safety Route Planner

A professional Flask web application that helps women find safer routes by showing **crowded vs isolated areas**. Uses real-time data from TomTom to identify populated, well-lit public spaces.

## 🎯 Purpose

Designed specifically for women's safety by showing:
- **Crowded areas** (GREEN) - Shopping malls, restaurants, transit hubs = MORE SAFE
- **Moderate areas** (ORANGE) - Some activity but less crowded
- **Isolated areas** (RED) - Few people, avoid especially at night

**More people = Safer routes**

## Features

- 🗺️ **Interactive Safety Map** - Visual representation of crowd density
- 📋 **Area Assessment** - Detailed safety scores for each zone
- 🎨 **Professional UI** - Clean, modern design
- 🟢 **Color-Coded Safety** - Green (safe/crowded), Orange (moderate), Red (isolated/avoid)
- 📊 **Safety Dashboard** - Real-time stats on safe vs unsafe areas
- 🔄 **Auto-Refresh** - Updates every 30 seconds
- 📱 **Responsive Design** - Works on mobile

## Safety Indicators

### Green (60-100%) - SAFE TO VISIT
- Shopping malls
- Restaurants & cafes
- Transit stations
- Hospitals
- Police stations
- Well-lit public spaces

### Orange (30-60%) - USE CAUTION
- Moderate foot traffic
- Some shops/services
- Mixed residential/commercial

### Red (0-30%) - AVOID IF POSSIBLE
- Few people around
- Isolated areas
- Low activity zones
- Especially avoid at night

## How It Works

1. **Detects Your Location** - Using GPS
2. **Scans Nearby Places** - Uses TomTom API to find:
   - Shopping centers
   - Restaurants & cafes
   - Transit hubs
   - Hospitals
   - Public spaces
3. **Calculates Safety** - More nearby places = MORE CROWDED = SAFER
4. **Shows on Map** - Color-coded circles showing safe vs unsafe areas

## Run it on your phone (with GPS location)

Phone browsers only allow Location over **HTTPS**, so the app serves HTTPS
by default (throwaway self-signed certificate):

1. **Install dependencies**:
   ```bash
   pip install -r requirements.txt
   ```
2. **Start the server**:
   ```bash
   python app.py
   ```
   Wait for the `Running on https://…` line, then read the printed address:
   ```
   PHONE (same Wi-Fi):  https://192.168.1.4:5000
   ```
3. **On the phone** (same Wi-Fi, mobile data off if it misbehaves):
   - Open **exactly** that `https://` address (the IP changes with networks).
   - Accept the warning once: Advanced → Proceed.
   - Tap **Allow** when asked for Location.
4. Desktop-only fast mode (no phone GPS): `USE_HTTPS=0 python app.py`,
   then open `http://localhost:5000`.

If the phone just spins: the scheme must match the server — `https://`
address needs the HTTPS server, `http://` needs the HTTP one. Check the
terminal banner for the right URL.

## Installation (desktop)

1. **Install Python** (3.8 or higher)

2. **Install dependencies**:
   ```bash
   cd traffic-monitor
   pip install -r requirements.txt
   ```

3. **Add your TomTom API key**:
   - Open `.env` file
   - 3. Configure environment variables:
   - Create a .env file in the project folder.
   - Add your TomTom API key as TOMTOM_API_KEY.
   - Never upload your .env file to GitHub.

4. **Run the application**:
   ```bash
   python app.py
   ```

5. **Open browser**:
   ```
   http://localhost:5000
   ```

## Usage Tips

### For Walking
- ✅ Choose GREEN routes - busy streets with shops
- ✅ Stay near transit stations
- ⚠️ Avoid RED zones, especially after darkc
- ⚠️ Share your route with friends

### Best Times
- Daytime: More accurate crowd data
- Evening: Check before leaving - some areas empty at night
- Weekend: Shopping areas busier = safer

### Emergency
- Look for POLICE STATION markers (highest safety)
- Head toward GREEN zones
- Transit stations usually have security

## Technologies Used

- **Backend**: Flask (Python)
- **Frontend**: HTML5, CSS3, JavaScript
- **Mapping**: Leaflet.js with OpenStreetMap
- **Data Source**: TomTom Places API
- **Safety Logic**: Crowd density calculation

## Privacy

- Location data stays on your device
- Not stored on servers
- Only used to find nearby safe places

## Disclaimer

This tool helps identify populated areas but is NOT a guarantee of safety. Always:
- Trust your instincts
- Stay aware of surroundings
- Have emergency contacts ready
- Inform someone of your route

## Support

For issues or suggestions, please report them.

---

**Made with care for women's safety** 💜
