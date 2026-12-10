# Layout Map in Physical Mode

## New map which shows the layout of design
Including hard macro and design boundary as basic feature. Layout map will be default type of map.

## Performace consideration
For standard cells which may be in tens of million count in large subsystem, the performance impact that creating and showing objects of each of them in PyQt5 GUI system would be a big concern.  

## Several alternative plan for standard cells:
1. Show each stdcell individual object as it is in GUI, but with some genius way to hide or skip details when there is no need to show, so that user does not feel the performace degradation in GUI.
2. Group stdcell together and show them just like a grep cloud or shadow in layout backhground, so user can see the distribution of stdcell intuitively.
