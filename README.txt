LIVE SUBTITLES
==============
Real-time subtitles for Teams meetings, or anything else playing on this PC.
Everything runs on this computer: no internet, no account, and no audio leaves
the PC.


STARTING
  Double-click "Start Subtitles.bat".
  For a desktop icon, double-click "Create desktop shortcut.bat" once.

  A dark bar appears near the bottom of the screen and stays on top of Teams.
  Subtitles appear as people speak, usually within a second of them pausing.
  Grey text is still being spoken and may change; white text is final.


USING THE BAR
  Move it ......... drag it anywhere
  Resize it ....... drag the small corner at the bottom right (taller = more lines)
  Options ......... right-click it (or click the menu icon at the top right):
                    pause, text size, background opacity, speech model,
                    which speaker/headphones to listen to, transcript on/off,
                    open the transcripts folder, quit
  Close it ........ the X at the top right


TRANSCRIPTS
  Saved in Documents\Subtitles, one file per session, with the time of every
  line. Turn this off with right-click > Save transcript.
  If you keep transcripts of meetings, let the other participants know.


TIPS
  * It listens to your speakers/headphones, not your microphone, so your own
    voice is not subtitled.
  * Plugging in headphones or speakers later is fine: it switches to them by
    itself within a few seconds.
  * If Teams uses a different speaker than your Windows default (Teams >
    Settings > Devices > Speaker), choose that one under right-click > Listen to.
  * It subtitles everything you hear, so pause videos or music during calls.
  * "Accurate" is the default model. On a slow laptop it switches to "Fast" by
    itself; you can also change it under right-click > Speech model.


USING IT ON ANOTHER LAPTOP (Windows 10 or 11, 64-bit)
  Copy this whole folder, or the LiveSubtitles zip, to the laptop, unzip it
  (for example into your user folder), and double-click "Start Subtitles.bat".
  There is nothing to install and you don't need admin rights.
  If Windows warns about the file, choose "Run" / "Run anyway". To stop the
  warning, right-click the zip > Properties > tick "Unblock" before unzipping.
  Work laptops may have IT rules that block programs like this one.


IF SOMETHING GOES WRONG
  Details are written to live_subtitles.log in this folder.
  Settings are kept in settings.json; delete it to reset everything.
