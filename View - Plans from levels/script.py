# -*- coding: utf-8 -*-
"""Plans from Levels - create plan views from selected levels in one go."""
__title__ = "Plans from\nLevels"
__doc__ = ("Create Floor / Ceiling / Structural plans from the project's levels, "
           "with a view template, a scope box and a custom name per level. "
           "Optionally adds any number of dependent views, each with its own scope box, to every plan.")

import re
import clr
clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")

from System.Windows import GridLength, GridUnitType, SystemParameters, Thickness, VerticalAlignment
from System.Windows.Controls import (Grid, ColumnDefinition, RowDefinition, CheckBox,
                                     TextBlock, TextBox, ComboBox, Button, Border)
from System.Windows.Media import Brushes

from Autodesk.Revit.DB import (
    FilteredElementCollector, Level, View, ViewPlan, ViewFamilyType, ViewFamily,
    ViewType, BuiltInCategory, BuiltInParameter, ElementId, Element,
    Transaction, TransactionGroup, ViewDuplicateOption
)
from pyrevit import revit, forms

doc = revit.doc

SCOPE_PARAM = BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP

FAMILY_LABEL = {
    ViewFamily.FloorPlan: u"Floor Plan",
    ViewFamily.CeilingPlan: u"Ceiling Plan",
    ViewFamily.StructuralPlan: u"Structural Plan",
}
VIEWTYPE_OF = {
    ViewFamily.FloorPlan: ViewType.FloorPlan,
    ViewFamily.CeilingPlan: ViewType.CeilingPlan,
    ViewFamily.StructuralPlan: ViewType.EngineeringPlan,
}
PLAN_TYPE_LABEL = {
    ViewType.FloorPlan: u"Floor Plan",
    ViewType.EngineeringPlan: u"Structural Plan",
    ViewType.CeilingPlan: u"Ceiling Plan",
    ViewType.AreaPlan: u"Area Plan",
}
# Revit lists Floor and Structural plan templates together, so treat them as one group
PLAN_GROUP = (ViewType.FloorPlan, ViewType.EngineeringPlan)
BAD_NAME_CHARS = re.compile(r"[\\:{}\[\]|;<>?`~]")


# ---------------------------------------------------------------------------
# Revit data
# ---------------------------------------------------------------------------
def elem_name(e):
    try:
        return e.Name
    except Exception:
        return Element.Name.GetValue(e)


def elevation_text(level):
    try:
        return level.get_Parameter(BuiltInParameter.LEVEL_ELEV).AsValueString() or u""
    except Exception:
        return u""


def template_controls_scopebox(tpl):
    """True when the view template includes the Scope Box parameter."""
    if tpl is None:
        return False
    try:
        pid = ElementId(SCOPE_PARAM)
        # controlled = the template can control it AND it is not in the "not included" list
        can_control = any(i == pid for i in tpl.GetTemplateParameterIds())
        not_controlled = any(i == pid for i in tpl.GetNonControlledTemplateParameterIds())
        return can_control and not not_controlled
    except Exception:
        return False


def unique_name(wanted, fallback, used):
    """Clean a wanted view name and make it unique (Revit needs unique view names)."""
    base = BAD_NAME_CHARS.sub(u"-", wanted).strip() or fallback
    final, n = base, 1
    while final in used:
        n += 1
        final = u"{} ({})".format(base, n)
    return final


def collect_data():
    levels = sorted(FilteredElementCollector(doc).OfClass(Level),
                    key=lambda l: l.Elevation)
    vfts = [v for v in FilteredElementCollector(doc).OfClass(ViewFamilyType)
            if v.ViewFamily in FAMILY_LABEL]
    order = {ViewFamily.StructuralPlan: 0, ViewFamily.FloorPlan: 1, ViewFamily.CeilingPlan: 2}
    vfts.sort(key=lambda v: (order[v.ViewFamily], elem_name(v).lower()))
    plans = [v for v in FilteredElementCollector(doc).OfClass(ViewPlan)]
    templates = sorted([v for v in FilteredElementCollector(doc).OfClass(View)
                        if v.IsTemplate],
                       key=lambda v: elem_name(v).lower())
    scopes = sorted(FilteredElementCollector(doc)
                    .OfCategory(BuiltInCategory.OST_VolumeOfInterest)
                    .WhereElementIsNotElementType(),
                    key=lambda e: elem_name(e).lower())
    return levels, vfts, plans, templates, scopes


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------
XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Plans from Levels" Width="1060" Height="780"
        WindowStartupLocation="CenterScreen" ShowInTaskbar="False"
        Background="#F3F4F6" FontFamily="Segoe UI">
  <Window.Resources>
    <Style x:Key="Pill" TargetType="Button">
      <Setter Property="Padding" Value="14,6"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" CornerRadius="8" Background="White"
                    BorderBrush="#9CA3AF" BorderThickness="1"
                    Padding="{TemplateBinding Padding}">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#E8EEFF"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="Primary" TargetType="Button">
      <Setter Property="Padding" Value="28,7"/>
      <Setter Property="Foreground" Value="White"/>
      <Setter Property="FontWeight" Value="SemiBold"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" CornerRadius="8" Background="#5B6CF0"
                    Padding="{TemplateBinding Padding}">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#4655D6"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
  </Window.Resources>

  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <Border Grid.Row="0" Background="#EEF0F4" Padding="20,14"
            BorderBrush="#D1D5DB" BorderThickness="0,0,0,1">
      <StackPanel>
        <TextBlock Text="Plans from Levels" FontSize="22" FontWeight="Bold"/>
        <TextBlock Text="Tick the levels, rename each view if you like, pick the options on the right, then click Create."
                   Foreground="#6B7280" Margin="0,2,0,0"/>
      </StackPanel>
    </Border>

    <Grid Grid.Row="1">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="*"/>
        <ColumnDefinition Width="360"/>
      </Grid.ColumnDefinitions>

      <!-- Levels -->
      <DockPanel Grid.Column="0" Margin="16,12,12,12">
        <StackPanel DockPanel.Dock="Top" Orientation="Horizontal" Margin="0,0,0,8">
          <Button Content="Select all" Style="{StaticResource Pill}" Margin="0,0,8,0"
                  Click="all_click"/>
          <Button Content="Select none" Style="{StaticResource Pill}" Click="none_click"/>
        </StackPanel>
        <Border DockPanel.Dock="Top" Background="#E4E6EA" CornerRadius="8,8,0,0" Padding="8,6">
          <Grid>
            <Grid.ColumnDefinitions>
              <ColumnDefinition Width="44"/>
              <ColumnDefinition Width="*"/>
              <ColumnDefinition Width="100"/>
              <ColumnDefinition Width="80"/>
              <ColumnDefinition Width="2*"/>
            </Grid.ColumnDefinitions>
            <TextBlock Grid.Column="1" Text="Level" FontWeight="SemiBold"/>
            <TextBlock Grid.Column="2" Text="Elevation" FontWeight="SemiBold"/>
            <TextBlock Grid.Column="3" Text="Existing" FontWeight="SemiBold"/>
            <TextBlock Grid.Column="4" Text="New view name" FontWeight="SemiBold"/>
          </Grid>
        </Border>
        <Border Background="White" BorderBrush="#D1D5DB" BorderThickness="1" Padding="8,4">
          <ScrollViewer VerticalScrollBarVisibility="Auto">
            <StackPanel x:Name="rows"/>
          </ScrollViewer>
        </Border>
      </DockPanel>

      <!-- Options -->
      <Border Grid.Column="1" Background="#EEF0F4" Padding="16,16,8,16"
              BorderBrush="#D1D5DB" BorderThickness="1,0,0,0">
        <ScrollViewer VerticalScrollBarVisibility="Auto">
        <StackPanel Margin="0,0,8,0">
          <TextBlock Text="View type" FontWeight="SemiBold" Margin="0,0,0,4"/>
          <ComboBox x:Name="cb_type" SelectionChanged="type_changed"/>

          <TextBlock Text="View template" FontWeight="SemiBold" Margin="0,16,0,4"/>
          <ComboBox x:Name="cb_tpl" SelectionChanged="tpl_changed"/>
          <TextBlock x:Name="txt_tpl_note" Foreground="#B45309" FontSize="11"
                     TextWrapping="Wrap" Margin="0,4,0,0"/>

          <TextBlock Text="Scope box" FontWeight="SemiBold" Margin="0,16,0,4"/>
          <ComboBox x:Name="cb_scope"/>
          <TextBlock x:Name="txt_scope_note" Foreground="#B45309" FontSize="11"
                     TextWrapping="Wrap" Margin="0,4,0,0"/>

          <TextBlock Text="Name pattern" FontWeight="SemiBold" Margin="0,16,0,4"/>
          <TextBox x:Name="txt_pattern" Height="28" VerticalContentAlignment="Center"/>
          <TextBlock Text="{}{Level} is replaced by the level name." Foreground="#6B7280"
                     FontSize="11" Margin="0,4,0,8"/>
          <Button Content="Apply to all names" Style="{StaticResource Pill}"
                  Click="apply_pattern_click"/>

          <Separator Margin="0,16,0,10"/>
          <CheckBox x:Name="chk_dep" Content="Create dependent views" FontWeight="SemiBold"
                    Click="dep_toggle"/>
          <StackPanel x:Name="dep_panel" IsEnabled="False" Margin="0,8,0,0">
            <TextBlock Text="Dependent views (created under every ticked level)" Margin="0,0,0,4"/>
            <Border Background="White" BorderBrush="#D1D5DB" BorderThickness="1" MinHeight="48">
              <ScrollViewer VerticalScrollBarVisibility="Auto" MaxHeight="230">
                <StackPanel x:Name="dep_rows" Margin="6,2"/>
              </ScrollViewer>
            </Border>
            <StackPanel Orientation="Horizontal" Margin="0,6,0,0">
              <Button Content="+ Add view" Style="{StaticResource Pill}" Padding="10,4"
                      Margin="0,0,6,0" Click="dep_add_click"/>
              <Button Content="+ One per scope box" Style="{StaticResource Pill}" Padding="10,4"
                      Margin="0,0,6,0" Click="dep_all_click"/>
              <Button Content="Clear" Style="{StaticResource Pill}" Padding="10,4"
                      Click="dep_clear_click"/>
            </StackPanel>
            <TextBlock x:Name="txt_dep_count" Foreground="#374151" FontSize="11"
                       Margin="0,6,0,0"/>
            <TextBlock Text="{}Each view has its own scope box and name. In a name, {View} = parent view, {Level} = level, {Scope} = scope box."
                       Foreground="#6B7280" FontSize="11" TextWrapping="Wrap" Margin="0,2,0,0"/>

            <TextBlock Text="Dependent view template" Margin="0,12,0,4"/>
            <ComboBox x:Name="cb_dep_tpl" SelectionChanged="dep_tpl_changed"/>
            <TextBlock x:Name="txt_dep_note" Foreground="#B45309" FontSize="11"
                       TextWrapping="Wrap" Margin="0,4,0,0"/>
          </StackPanel>
        </StackPanel>
        </ScrollViewer>
      </Border>
    </Grid>

    <Border Grid.Row="2" Background="#EEF0F4" Padding="16,10"
            BorderBrush="#D1D5DB" BorderThickness="0,1,0,0">
      <DockPanel>
        <StackPanel DockPanel.Dock="Right" Orientation="Horizontal">
          <Button Content="Cancel" Style="{StaticResource Pill}" Width="90"
                  Margin="0,0,10,0" Click="cancel_click"/>
          <Button Content="Create Plans" Style="{StaticResource Primary}"
                  Click="create_click"/>
        </StackPanel>
        <TextBlock x:Name="txt_status" VerticalAlignment="Center" Foreground="#6B7280"/>
      </DockPanel>
    </Border>
  </Grid>
</Window>
"""


class PlansWindow(forms.WPFWindow):
    ready = False
    n_match = 0

    def __init__(self, levels, vfts, plans, templates, scopes):
        forms.WPFWindow.__init__(self, XAML, literal_string=True)
        area = SystemParameters.WorkArea         # already in scaled units
        self.Width = min(self.Width, area.Width)
        self.Height = min(self.Height, area.Height)
        self.levels, self.vfts, self.plans = levels, vfts, plans
        self.all_tpls, self.scopes = templates, scopes
        self.tpls = [None]
        self.rows_data = []          # [{"level", "chk", "exist", "name"}]
        self.result = None
        self.txt_pattern.Text = u"{Level} - Plan"

        self.cb_type.ItemsSource = [u"{}:  {}".format(FAMILY_LABEL[v.ViewFamily], elem_name(v))
                                    for v in vfts]
        self.cb_scope.ItemsSource = [u"<None>"] + [elem_name(s) for s in scopes]
        self.cb_scope.SelectedIndex = 0
        self.dep_rows_data = []      # [{"panel", "scope" (ComboBox), "name" (TextBox)}]
        self.build_rows()
        self.ready = True
        if vfts:
            self.cb_type.SelectedIndex = 0       # fills templates + counts
        else:
            self.txt_status.Text = u"No plan view types found in this project."
        self.update_status()

    # ---- rows ------------------------------------------------------------
    def build_rows(self):
        widths = [GridLength(44), GridLength(1, GridUnitType.Star), GridLength(100),
                  GridLength(80), GridLength(2, GridUnitType.Star)]
        for lvl in self.levels:
            g = Grid()
            g.Margin = Thickness(0, 2, 0, 2)
            for w in widths:
                cd = ColumnDefinition()
                cd.Width = w
                g.ColumnDefinitions.Add(cd)

            chk = CheckBox()
            chk.IsChecked = True
            chk.VerticalAlignment = VerticalAlignment.Center
            chk.Margin = Thickness(8, 0, 0, 0)
            chk.Click += self.row_changed

            name_tb = TextBlock()
            name_tb.Text = elem_name(lvl)
            name_tb.VerticalAlignment = VerticalAlignment.Center
            elev_tb = TextBlock()
            elev_tb.Text = elevation_text(lvl)
            elev_tb.VerticalAlignment = VerticalAlignment.Center
            exist_tb = TextBlock()
            exist_tb.VerticalAlignment = VerticalAlignment.Center
            new_tb = TextBox()
            new_tb.Height = 26
            new_tb.VerticalContentAlignment = VerticalAlignment.Center
            new_tb.Margin = Thickness(0, 0, 4, 0)

            for col, el in enumerate((chk, name_tb, elev_tb, exist_tb, new_tb)):
                Grid.SetColumn(el, col)
                g.Children.Add(el)
            self.rows.Children.Add(g)
            self.rows_data.append({"level": lvl, "chk": chk, "exist": exist_tb,
                                   "name": new_tb})
        self.apply_pattern()

    def apply_pattern(self):
        pattern = self.txt_pattern.Text or u"{Level}"
        for r in self.rows_data:
            r["name"].Text = pattern.replace(u"{Level}", elem_name(r["level"]))

    def update_existing(self):
        i = self.cb_type.SelectedIndex
        if i < 0:
            return
        vt = VIEWTYPE_OF[self.vfts[i].ViewFamily]
        counts = {}
        for v in self.plans:
            if v.IsTemplate or v.ViewType != vt:
                continue
            try:
                k = v.GenLevel.Id.ToString()
            except Exception:
                continue
            counts[k] = counts.get(k, 0) + 1
        for r in self.rows_data:
            n = counts.get(r["level"].Id.ToString(), 0)
            r["exist"].Text = u"{} plan{}".format(n, u"" if n == 1 else u"s") if n else u"-"

    def show_error(self, msg):
        self.txt_status.Foreground = Brushes.Firebrick
        self.txt_status.Text = msg

    def update_status(self):
        self.txt_status.Foreground = Brushes.Gray
        n = sum(1 for r in self.rows_data if r["chk"].IsChecked)
        self.txt_status.Text = u"{} of {} levels selected".format(n, len(self.rows_data))
        self.update_dep_count()

    # ---- options ---------------------------------------------------------
    def type_changed(self, sender, args):
        if not self.ready or self.cb_type.SelectedIndex < 0:
            return
        vt = VIEWTYPE_OF[self.vfts[self.cb_type.SelectedIndex].ViewFamily]
        # a real plan of this view type lets Revit itself say which templates fit
        sample = None
        for v in self.plans:
            if not v.IsTemplate and v.ViewType == vt:
                sample = v
                break

        def fits(t):
            if t.ViewType == vt:
                return True
            if vt in PLAN_GROUP and t.ViewType in PLAN_GROUP:
                return True
            if sample is not None:
                try:
                    return bool(sample.IsValidViewTemplate(t.Id))
                except Exception:
                    return False
            return False

        match = [t for t in self.all_tpls if fits(t)]
        others = [t for t in self.all_tpls
                  if t not in match and t.ViewType in PLAN_TYPE_LABEL]
        self.n_match = len(match)
        self.tpls = [None] + match + others
        labels = [u"<None>"] + [elem_name(t) for t in match]
        labels += [u"{}   [{} template]".format(elem_name(t), PLAN_TYPE_LABEL[t.ViewType])
                   for t in others]
        self.cb_tpl.ItemsSource = labels
        # dependent list: [same as parent, None] + the same templates as above
        dep_labels = [u"<Same as parent view>", u"<None>"]
        for lbl, t in zip(labels[1:], self.tpls[1:]):
            mark = u"   [controls scope box]" if template_controls_scopebox(t) else u""
            dep_labels.append(lbl + mark)
        self.cb_dep_tpl.ItemsSource = dep_labels
        self.cb_dep_tpl.SelectedIndex = 0
        self.cb_tpl.SelectedIndex = 0
        self.tpl_changed(None, None)
        self.update_existing()

    def tpl_changed(self, sender, args):
        if not self.ready:
            return
        i = self.cb_tpl.SelectedIndex
        tpl = self.tpls[i] if 0 < i < len(self.tpls) else None
        controlled = template_controls_scopebox(tpl)
        if controlled:
            self.cb_scope.SelectedIndex = 0      # scope box falls back to None
        self.cb_scope.IsEnabled = (not controlled) and bool(self.scopes)
        if controlled:
            self.txt_scope_note.Text = u"The view template controls the scope box, so it cannot be chosen here."
        elif not self.scopes:
            self.txt_scope_note.Text = u"No scope boxes in this project."
        else:
            self.txt_scope_note.Text = u""

        if len(self.tpls) == 1:
            self.txt_tpl_note.Text = u"No plan view templates found in this project."
        elif tpl is not None and i > self.n_match:
            self.txt_tpl_note.Text = (
                u"This is a {} template, which may not fit the chosen view type. "
                u"If Revit rejects it, the error is reported after creating.".format(
                    PLAN_TYPE_LABEL.get(tpl.ViewType, u"different-type")))
        elif self.n_match == 0:
            self.txt_tpl_note.Text = u"No template matches this view type; other plan templates are listed with their type."
        else:
            self.txt_tpl_note.Text = u""
        self.update_dep_note()

    def selected_tpl(self):
        i = self.cb_tpl.SelectedIndex
        return self.tpls[i] if 0 < i < len(self.tpls) else None

    def selected_dep_tpl(self):
        """Template for the dependent views: 0 = same as parent, 1 = none, 2+ = list."""
        i = self.cb_dep_tpl.SelectedIndex
        if i <= 0:
            return self.selected_tpl()
        if i == 1:
            return None
        k = i - 1                                # self.tpls[0] is the <None> entry
        return self.tpls[k] if k < len(self.tpls) else None

    def update_dep_note(self):
        if not self.ready:
            return
        if not self.chk_dep.IsChecked:
            self.txt_dep_note.Text = u""
        elif template_controls_scopebox(self.selected_dep_tpl()):
            self.txt_dep_note.Text = (u"This template controls the scope box, so every dependent "
                                      u"view would get the same one. Pick a template that does not.")
        elif not self.scopes:
            self.txt_dep_note.Text = u"No scope boxes in this project."
        else:
            self.txt_dep_note.Text = u""

    def dep_add_row(self, scope_index=None, pattern=u"{View} - {Scope}"):
        if not self.scopes:
            self.update_dep_note()
            return
        if scope_index is None:                  # first scope box not used yet
            used_idx = set(r["scope"].SelectedIndex for r in self.dep_rows_data)
            free = [i for i in range(len(self.scopes)) if i not in used_idx]
            scope_index = free[0] if free else 0

        outer = Border()
        outer.BorderBrush = Brushes.LightGray
        outer.BorderThickness = Thickness(0, 0, 0, 1)
        outer.Padding = Thickness(0, 4, 0, 6)

        g = Grid()
        for h in (GridLength.Auto, GridLength.Auto):
            rd = RowDefinition()
            rd.Height = h
            g.RowDefinitions.Add(rd)
        c0, c1 = ColumnDefinition(), ColumnDefinition()
        c0.Width = GridLength(1, GridUnitType.Star)
        c1.Width = GridLength.Auto
        g.ColumnDefinitions.Add(c0)
        g.ColumnDefinitions.Add(c1)

        cb = ComboBox()
        cb.ItemsSource = [elem_name(sc) for sc in self.scopes]
        cb.SelectedIndex = scope_index
        Grid.SetRow(cb, 0)
        Grid.SetColumn(cb, 0)

        tb = TextBox()
        tb.Text = pattern
        tb.Height = 26
        tb.VerticalContentAlignment = VerticalAlignment.Center
        tb.Margin = Thickness(0, 4, 0, 0)
        Grid.SetRow(tb, 1)
        Grid.SetColumn(tb, 0)
        Grid.SetColumnSpan(tb, 2)

        btn = Button()
        btn.Content = u"\u2715"
        btn.Width = 26
        btn.Margin = Thickness(6, 0, 0, 0)
        btn.ToolTip = u"Remove this dependent view"

        def make_remove(o):
            def handler(sender, args):
                self.dep_remove_row(o)
            return handler
        btn.Click += make_remove(outer)
        Grid.SetRow(btn, 0)
        Grid.SetColumn(btn, 1)

        for el in (cb, btn, tb):
            g.Children.Add(el)
        outer.Child = g
        self.dep_rows.Children.Add(outer)
        self.dep_rows_data.append({"panel": outer, "scope": cb, "name": tb})
        self.update_dep_count()

    def dep_remove_row(self, panel):
        self.dep_rows.Children.Remove(panel)
        self.dep_rows_data = [r for r in self.dep_rows_data if r["panel"] is not panel]
        self.update_dep_count()

    def dep_clear(self):
        self.dep_rows.Children.Clear()
        self.dep_rows_data = []

    def update_dep_count(self):
        n = len(self.dep_rows_data)
        lv = sum(1 for r in self.rows_data if r["chk"].IsChecked)
        if n == 0:
            self.txt_dep_count.Text = u"No dependent views added yet."
        else:
            self.txt_dep_count.Text = u"{} dependent view{} per level  x  {} level{}  =  {} new views".format(
                n, u"" if n == 1 else u"s", lv, u"" if lv == 1 else u"s", n * lv)

    def dep_add_click(self, sender, args):
        self.dep_add_row()

    def dep_all_click(self, sender, args):
        if not self.scopes:
            self.update_dep_note()
            return
        self.dep_clear()
        for i in range(len(self.scopes)):
            self.dep_add_row(scope_index=i)
        self.update_dep_count()

    def dep_clear_click(self, sender, args):
        self.dep_clear()
        self.update_dep_count()

    def dep_toggle(self, sender, args):
        self.dep_panel.IsEnabled = bool(self.chk_dep.IsChecked)
        self.update_dep_note()
        self.update_status()

    def dep_tpl_changed(self, sender, args):
        self.update_dep_note()
        if self.ready:
            self.update_status()

    # ---- buttons ---------------------------------------------------------
    def row_changed(self, sender, args):
        self.update_status()

    def all_click(self, sender, args):
        for r in self.rows_data:
            r["chk"].IsChecked = True
        self.update_status()

    def none_click(self, sender, args):
        for r in self.rows_data:
            r["chk"].IsChecked = False
        self.update_status()

    def apply_pattern_click(self, sender, args):
        self.apply_pattern()

    def cancel_click(self, sender, args):
        self.Close()

    def create_click(self, sender, args):
        if self.cb_type.SelectedIndex < 0:
            return
        items = [(r["level"], (r["name"].Text or u"").strip())
                 for r in self.rows_data if r["chk"].IsChecked]
        if not items:
            self.show_error(u"Tick at least one level.")
            return
        ti = self.cb_tpl.SelectedIndex
        si = self.cb_scope.SelectedIndex
        tpl = self.tpls[ti] if 0 < ti < len(self.tpls) else None
        scope = None
        if self.cb_scope.IsEnabled and 0 < si <= len(self.scopes):
            scope = self.scopes[si - 1]
        dep = None
        if self.chk_dep.IsChecked:
            if not self.dep_rows_data:
                self.show_error(u"Add at least one dependent view (+ Add view).")
                return
            dtpl = self.selected_dep_tpl()
            if template_controls_scopebox(dtpl):
                self.show_error(u"Cannot create: the dependent view template controls the "
                                u"scope box. Pick another one (see the note on the right).")
                self.txt_dep_note.BringIntoView()
                return
            views = []
            for r in self.dep_rows_data:
                si = r["scope"].SelectedIndex
                if si < 0:
                    continue
                views.append((self.scopes[si], r["name"].Text or u"{View} - {Scope}"))
            dep = {"template": dtpl, "views": views}
        self.result = {"vft": self.vfts[self.cb_type.SelectedIndex],
                       "template": tpl, "scope": scope, "items": items, "dep": dep}
        self.Close()


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------
def create_dependent(parent, parent_name, lvl_name, sb, pattern, dep, used):
    """Duplicate `parent` as a dependent view, then template + scope box. Returns its name."""
    sb_name = elem_name(sb)
    wanted = (pattern.replace(u"{View}", parent_name)
              .replace(u"{Level}", lvl_name).replace(u"{Scope}", sb_name))
    name = unique_name(wanted, u"{} - {}".format(parent_name, sb_name), used)
    t = Transaction(doc, "Create dependent view")
    t.Start()
    try:
        dv = doc.GetElement(parent.Duplicate(ViewDuplicateOption.AsDependent))
        dv.Name = name
        dtpl = dep["template"]
        if dtpl is not None:                     # 1) view template first
            dv.ViewTemplateId = dtpl.Id
        elif dv.ViewTemplateId != ElementId.InvalidElementId:
            dv.ViewTemplateId = ElementId.InvalidElementId
        dv.get_Parameter(SCOPE_PARAM).Set(sb.Id)  # 2) then the scope box
        try:
            dv.CropBoxActive = True              # make sure the scope box crop shows
        except Exception:
            pass                                 # e.g. crop is controlled by the template
        t.Commit()
    except Exception:
        t.RollBack()
        raise
    used.add(name)
    return name


def create_plans(res):
    vft, tpl, scope, dep = res["vft"], res["template"], res["scope"], res.get("dep")
    scope_free = scope is not None and not template_controls_scopebox(tpl)
    used = set(elem_name(v) for v in FilteredElementCollector(doc).OfClass(View))
    created, dep_created, renamed, errors = [], [], [], []

    tg = TransactionGroup(doc, "Create plans from levels")
    tg.Start()
    for lvl, wanted in res["items"]:
        lvl_name = elem_name(lvl)
        final = unique_name(wanted, lvl_name, used)   # Revit needs unique view names
        view = None
        t = Transaction(doc, "Create plan")
        t.Start()
        try:
            view = ViewPlan.Create(doc, vft.Id, lvl.Id)
            view.Name = final
            if tpl is not None:                  # 1) view template first
                view.ViewTemplateId = tpl.Id
            if scope_free:                       # 2) then the scope box
                view.get_Parameter(SCOPE_PARAM).Set(scope.Id)
            t.Commit()
            used.add(final)
            created.append(final)
            if final != wanted:
                renamed.append(u"{}  ->  {}".format(wanted, final))
        except Exception as ex:
            t.RollBack()
            view = None
            errors.append(u"{}: {}".format(lvl_name, ex))

        if view is None or dep is None:
            continue
        for sb, pattern in dep["views"]:         # each dependent: its own scope box + name
            try:
                dep_created.append(create_dependent(view, final, lvl_name, sb, pattern,
                                                    dep, used))
            except Exception as ex:
                errors.append(u"{} / {} (dependent): {}".format(lvl_name, elem_name(sb), ex))
    tg.Assimilate()

    msg = [u"Created {} plan view{}.".format(len(created), u"" if len(created) == 1 else u"s")]
    if dep is not None:
        msg.append(u"Created {} dependent view{}.".format(
            len(dep_created), u"" if len(dep_created) == 1 else u"s"))
    if renamed:
        msg.append(u"\nRenamed (name already used or invalid):\n  " + u"\n  ".join(renamed))
    if errors:
        msg.append(u"\nFailed:\n  " + u"\n  ".join(errors))
    forms.alert(u"\n".join(msg), title="Plans from Levels")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
if doc.IsFamilyDocument:
    forms.alert("Run this tool in a project, not in the Family Editor.", exitscript=True)

levels, vfts, plans, templates, scopes = collect_data()
if not levels:
    forms.alert("This project has no levels.", exitscript=True)

win = PlansWindow(levels, vfts, plans, templates, scopes)
win.ShowDialog()
if win.result is not None:
    create_plans(win.result)
