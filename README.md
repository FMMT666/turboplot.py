turboplot.py
============

Ultra-fast, PyGame-powered data plotter for very large numeric CSV files.

Works on all platforms that support Python and PyGame:

  - macOS
  - Linux
  - Windoze
  - ...

---------------------------------------------------------------------------------------------

---
## FEATURES (current)

  - fast graphical display of large CSV data sets
  - fast zoom/pan
  - spike/peak suppression filter for Y auto-ranging
  - peak detection
  - x-axis markers incl. time difference display
  - ...

---
## LIMITATIONS (current)

  - experimental state
  - fixed data format (see usage below)
  - ...


---
## INSTALLATION

Requirements:

 - Python 3
 - pygame

If you don't have pygame installed (or are not sure), install it with:

    pip install pygame

or

    pip3 install pygame

depending on your Python installation.


### Linux, macOS

Just copy `turboplot.py` to a directory in your PATH and make it executable:

    chmod +x ./turboplot.py

If `python3` does not invoke your Python interpreter, you need to change
the first line in `turboplot.py` to

    #!/usr/bin/env python

although this is not recommended. It is better to fix your installation and symlinks.


### Windows

In case you dislike typing

    python3 d:\pathtowherever\longwindozepath\turboplot.py

consider creating a batch file

    @echo off
    where py >nul 2>nul && py "%~dp0turboplot.py" %* && goto :eof
    python "%~dp0turboplot.py" %*

and store it, together with `turboplot.py`, in a directory within your PATH.


---
## USAGE


### DATA FORMAT

Currently, in its experimental state, the CSV data format is fixed and has to be:

  - at least three columns
  - separated by semicolon
  - 1st column, date: YYYY-MM-DD
  - 2nd column, time: HH:MM:SS
  - 3rd+ columns: numerical data
  - a maximum of 9 data columns supported

Example:

    YYYY-MM-DD; HH:MM:SS; DATA1; DATA2; ... DATA9

Real example:

    [...]
    2026-04-21; 15:31:05; 17986.569; 5.441; 86
    2026-04-21; 15:31:08; 17986.569; 5.441; 86
    2026-04-21; 15:31:11; 17986.569; 5.441; 90
    2026-04-21; 15:31:14; 17986.569; 5.441; 71
    2026-04-21; 15:31:17; 17986.569; 5.441; 71
    2026-04-21; 15:31:20; 17986.569; 5.441; 3
    2026-04-21; 15:31:23; 17986.569; 5.441; -52
    2026-04-21; 15:31:26; 17986.569; 5.441; 11
    2026-04-21; 15:31:29; 17986.569; 5.441; 11
    2026-04-21; 15:31:32; 17986.569; 5.441; 83
    2026-04-21; 15:31:35; 17986.569; 5.441; -14
    2026-04-21; 15:31:38; 17986.569; 5.441; -14
    2026-04-21; 15:31:41; 17986.569; 5.441; -132
    2026-04-21; 15:31:44; 17986.569; 5.441; -132
    2026-04-21; 15:31:47; 17986.569; 5.441; -149
    2026-04-21; 15:31:51; 17986.569; 5.441; 13
    2026-04-21; 15:31:54; 17986.569; 5.441; 13
    [...]


### START

    turboplot.py <CSV File>

or

    python3 turboplot.py <CSV File>

Some hints are shown in the status bar at the bottom.

While loading, turboplot.py continuously auto-adjusts the Y scale.  
Depending on the data and on peaks that may not yet be detected while background
loading is still in progress, the scale can temporarily flicker.

If a very large single-sample glitch is detected (orders of magnitude above or below the
rest of the data set), the scale will adapt to it. You can reduce this effect by
enabling the outlier filter with "f" (lowercase).


### OPERATION

  - Mouse wheel up: zoom in
  - Mouse wheel down: zoom out
  - Left mouse button (hold + move): pan
  - Right mouse button: set marker M1
  - Middle mouse button: set marker M2

Please note the difference between lowercase and uppercase keys:

    1..9    select data column
    y       re-autoscale Y axis
    Y       expand current Y range by +10%
    f       increase outlier filter level
    F       decrease outlier filter level
    g       increase gap threshold
    G       decrease gap threshold
    r       reset full time range and Y lock
    q/Esc   quit



---
## TODO
  - check remote X session framebuffer workaround ("export display", ssh -XY ...)
  - more than the currently fixed date/time format
  - data markers
  - multiple column display
  - config file
  - sub-second resolution
  - ...


---
## NEWS

### CHANGES 2026/04/27:
    - added peak detection
    - added line draw for last zoom steps
    - fixed zoom "jumps"

### CHANGES 2026/04/26:
    - initial version


---
Have fun  
FMMT666(ASkr)  


[1]: https://www.pygame.org/docs/
