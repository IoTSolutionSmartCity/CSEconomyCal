The kill feed is read with the game's own icons, stored in ../killfeed_icons.json.
You do not need to add anything here for the normal weapons.

killfeed_icons.json holds the weapon icons and kill marks (headshot, noscope
and so on) that CS2 draws in the kill feed, as 96-pixel-tall black and white
shapes. They were drawn from the game's SVG icon files, which belong to Valve.
The program scales them to the size of the kill feed line on your screen.

Use this folder only for an icon the file does not have, such as a new weapon.
Put it here as a 24-bit or 32-bit BMP. The file name is the label shown on the
screen, for example AK47.bmp. To make one: open a pc/captures/kill_*.bmp from
your own game, cut out the white weapon icon, and save it here. A loose cut is
fine, the dark margin is trimmed. A BMP only matches at the resolution it was
cut from. New files are picked up without a restart.
