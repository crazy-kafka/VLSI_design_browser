## Highlight hierarchy in layout map
# In VLSI physical design, it is important to know the distribution of various modules in design so that engineer is able to checked whether cell placement is met with micro-arhitecture and dataflow. 

# This feature is based on layout map feature
Display color of certain highlighted hierarchy in layout map.

# User interface
1. Add new botton named "Highlight" in GUI. It will show Hierarchy Highlight Panel. In panel, there are rows of name box and color button pair. Name box is used for hierarchical name input, and color button will show a color selection window with some predefined color, or user can input RGB color. User can add new row for more hierarchy highlight. In Hierarchy Highlight Panel, the hierarchy highlight config with json format is supported with format:
{
    "hierarchy_name": "RGB or color name",
}
Hierarchy Highlight Panel also require a button to dump config file based on current highlight situation for next use.

2. In hierarchy tree, when right click on a hierarchy name, it will show highlight and dehighlight in context menu. Highlight click will activate color selection panel. Hierarchy Highlight Panel will be updated by the the highlight and dehighlighted action simutaneously.  
