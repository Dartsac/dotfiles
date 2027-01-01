"""The name of the generated sprite font (color_font.py), readable without fontTools."""
import hashlib

from characters import COLORS
from sprites import CHARACTERS

# A running Ghostty keeps the font it has loaded: a changed file under the
# same family name is not read again, and a sprite added since shows as "?".
# So the name carries a tag that changes with the drawings and their colors'
# names. Ghostty's local override names the family (a test checks that it and
# its example name the current one); reloading Ghostty's config then loads the
# new font, with nothing restarted. A palette's color values are not in the tag:
# after a switch of theme variant the name is the same, and Ghostty must restart.
TAG = hashlib.sha1(repr((sorted(COLORS.items()), CHARACTERS)).encode()).hexdigest()[:4]
FAMILY = "Herdr Sprites Pixel " + TAG
FILES = "HerdrSpritesPixel-%s-%%s.ttf" % TAG
