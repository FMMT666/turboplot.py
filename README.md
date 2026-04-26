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
## FEATURES (yet)

  - ...


### SOME SCREENSHOTS

t.b.d.

[...]


---
## INSTALLATION

Requirements:

 - Python 3
 - PyGame

In case you don't have PyGame installed or are not sure, get it with:

    pip install pygame

or

    pip3 install pygame

depending on your Python installation.


### Linux, macOS

Just copy ```turboplot.py``` to a directory in your path and make it executable:

    chmod +x ./turboplot.py

If ```python3``` does not invoke your Python interpreter, you need to change
the first line in ```turboplot.py``` to

    #!/usr/bin/env python

although I would not recommend this. Go fix your installation and symlinks instead.


### Windows

In case you dislike typing

    python3 d:\pathtowherever\longwindozepath\turboplot.py

consider creating a batch file

    @echo off
    where py >nul 2>nul && py "%~dp0turboplot.py" %* && goto :eof
    python "%~dp0turboplot.py" %*

and store it, together with turboplot.py, in a directory within your PATH variable.


---
## USAGE

    turboplot.py <CSV File>

or

    python3 turboplot.py <CSV File>

Some hints are in the status bar on the bottom.


[...]


---
## TODO
    - a lot


---
## NEWS

### CHANGES 2026/04/26:
    - initial version


---
Have fun  
FMMT666(ASkr)  


[1]: https://www.pygame.org/docs/
