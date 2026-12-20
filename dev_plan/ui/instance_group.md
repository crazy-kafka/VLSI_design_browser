## The concept of instance group
Intance group means of a group of cells matchinhg certain condition. For example, the group of B/I_dyn should meet the condition (is_buffer == True or is_inverter == True).
In physical design, a PD engineer ususally pay attention to specific group of cell in design for cell distribution, power and IRDrop risk analysis. In current hierarchy tree, all metrics are actually a combination of cell group with a certain computation on cell attribute. Simplest example is area(which is sum of cell area by all standard cells)

## New user interface to define instance group for custom metric analysis in hierarchy tree
1. A new panel is provided to user for instance group defining. User is required to define group name, matching condition and custom metric.
2. In panel, user is able to specify matching condition by cell attribute constraint. Multiple matching conditions are allowed to add, and they have "OR relation" like (condition1 or condition2 or ...). 
3. A attribute condition panel will be provided to specify the constranit. The attributes have instance name, cell name, area, and so on. By attribute data type, there are different contraint specification method, and user do not need to specify all attributes in each round, if certain attribute is untouched, this attribute will not be used in condition matching. I will show a example in below:
attribute               type    contraint
cell_name               str     text_box(regexp matching)
is_combinational_cell   bool    check_box
drive_size              int     min_value_box max_value_box
4. For custome metric analysis, tool will provide serveral pre-defined computation methods, multiple method can be selected for a instance group and custome metric default name will be groupName_metricBaseName, and user can specify a unique name:
area count ULVT_ratio mb_ratio D1D2_ratio bit_count dynamic_power leakage_power total_power dynamic_ratio leakage_ratio total_ratio
5. Add dump&load instance group config interface in panel.
{
   "metrics": [
     {
       "name": "zzz",
       "metric_group": "custom",
       "instance_group": "aaa",
       "compute": "xxx",
     }
   ]，
   "instance_group": [
      {
        "name": "aaa",
        "match": [
          {"is_buffer": true},
          {"is_inverter": true}
        ]
      }
   ]
 }
6. In highlight panel, user is able to highlight certain custom instance group in layout map.

## All metrics is instance_group + attribute_computation
Currently we have common and power metric groups. Create a new group named "custom" to display custom metric for instance group. 
For buildin metrics in common and power group, refactor them as buildin config file as same format as instance group config file.

## Provide ASCII GUI layout in your plan.

