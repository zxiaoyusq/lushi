"""Developer step inspection for the app's input adapter (one reversible card selection)."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import time
from lushi.config import Config, DATA
from lushi.engine import Engine
from lushi.driver import WindowsDriver, Layout
from lushi.cards import Cards
from lushi.vision import Vision

sys.stdout.reconfigure(encoding="utf-8")
e = Engine(Config.load(), emit=lambda x: print(x, flush=True))
e.driver = WindowsDriver(e.stop_event, e.config.install_dir)
e.layout = Layout(e.config, e.driver)
e.vision = Vision()
e.cards = Cards()
e.follower.poll()
s = e.follower.parser.state
e.cards.enrich(s)
entity = next(c for c in s.group(s.local_id, "HAND") if c.name == sys.argv[1])
e.driver.click((.91, .7), right=True)
point = e.locate_hand(s, entity.id)
print('verified_point', point, e.driver.absolute(point), flush=True)
e.driver.capture().save(DATA/'debug-hover.png')
e.driver.click(point)
time.sleep(.5)
e.driver.capture().save(DATA/'debug-selected.png')
print('selected, stopped before destination', flush=True)
