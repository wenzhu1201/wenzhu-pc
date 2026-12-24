# UIA 控件操作：给「文竹」用来精确定位界面元素，而不是靠猜坐标
# 用法：
#   uia.ps1 -Action list [-Max 40] [-Window "标题片段"]
#   uia.ps1 -Action click -Name "开始" [-Type Button] [-Window "..."]
# 输出：JSON（UTF-8）
param(
    [Parameter(Mandatory = $true)][ValidateSet("list", "click")][string]$Action,
    [string]$Name = "",
    [string]$Type = "",
    [string]$Window = "",
    [int]$Max = 40
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Windows.Forms | Out-Null

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WzMouse {
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, uint dwData, UIntPtr dwExtraInfo);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    public const uint LEFTDOWN = 0x0002, LEFTUP = 0x0004;
    public static void Click(int x, int y) {
        SetCursorPos(x, y);
        System.Threading.Thread.Sleep(40);
        mouse_event(LEFTDOWN, 0, 0, 0, UIntPtr.Zero);
        System.Threading.Thread.Sleep(30);
        mouse_event(LEFTUP, 0, 0, 0, UIntPtr.Zero);
    }
}
"@

$AE = [System.Windows.Automation.AutomationElement]
$TS = [System.Windows.Automation.TreeScope]
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker

$OVERLAY = @("suspension-renderer", "光标精灵", "PawPal", "Program Manager", "Windows 输入体验",
             "Microsoft Text Input Application", "MSCTFIME UI", "Default IME", "")

function Get-Scope {
    if ($Window) {
        $cond = New-Object System.Windows.Automation.PropertyCondition($AE::NameProperty, $Window)
        $w = $AE::RootElement.FindFirst($TS::Children, $cond)
        if ($w) { return $w }
        # 顶层没找到 -> 整棵树里找名字包含的
        $all = $AE::RootElement.FindAll($TS::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
        foreach ($k in $all) {
            try {
                if ($k.Current.Name -like "*$Window*" -and $k.Current.BoundingRectangle.Width -gt 80) { return $k }
            } catch { }
        }
    }
    # 默认：真正的前台窗口（排除我们自己的贴片/光标层）
    try {
        $hwnd = [WzMouse]::GetForegroundWindow()
        $fg = $AE::FromHandle($hwnd)
        if ($fg -and $OVERLAY -notcontains $fg.Current.Name) { return $fg }
    } catch { }
    $desktop = $AE::RootElement
    $kids = $desktop.FindAll($TS::Children, [System.Windows.Automation.Condition]::TrueCondition)
    foreach ($k in $kids) {
        try {
            if ($k.Current.IsOffscreen) { continue }
            if ($OVERLAY -contains $k.Current.Name) { continue }
            $r = $k.Current.BoundingRectangle
            if ($r.Width -gt 300 -and $r.Height -gt 200) { return $k }
        } catch { }
    }
    return $desktop
}

$CLICKABLE = @(
    "ControlType.Button", "ControlType.MenuItem", "ControlType.Hyperlink",
    "ControlType.TabItem", "ControlType.ListItem", "ControlType.CheckBox",
    "ControlType.RadioButton", "ControlType.Edit", "ControlType.ComboBox",
    "ControlType.TreeItem", "ControlType.SplitButton", "ControlType.Text"
)

try {
    $scope = Get-Scope
    if ($Action -eq "list") {
        $all = $scope.FindAll($TS::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
        $items = @()
        $seen = @{}
        foreach ($e in $all) {
            try {
                if (-not $e.Current.IsEnabled) { continue }
                if ($e.Current.IsOffscreen) { continue }
                $t = $e.Current.ControlType.ProgrammaticName
                if ($CLICKABLE -notcontains $t) { continue }
                $n = $e.Current.Name
                if (-not $n) { continue }
                $r = $e.Current.BoundingRectangle
                if ($r.Width -le 0 -or $r.Height -le 0) { continue }
                $key = "$n|$t"
                if ($seen.ContainsKey($key)) { continue }
                $seen[$key] = 1
                $items += [pscustomobject]@{
                    name = $n
                    type = $t.Replace("ControlType.", "")
                    id   = $e.Current.AutomationId
                    x    = [int]($r.X + $r.Width / 2)
                    y    = [int]($r.Y + $r.Height / 2)
                }
                if ($items.Count -ge $Max) { break }
            } catch { }
        }
        $out = @{ ok = $true; window = $scope.Current.Name; count = $items.Count; items = $items }
        [Console]::OutputEncoding = [Text.Encoding]::UTF8
        $out | ConvertTo-Json -Depth 5 -Compress
        exit 0
    }

    if ($Action -eq "click") {
        if (-not $Name) { '{"ok":false,"error":"click 需要 -Name"}' ; exit 1 }
        $target = $null
        $fallback = $null
        foreach ($scopeEl in @($scope, $AE::RootElement)) {
            if ($target) { break }
            $all = $scopeEl.FindAll($TS::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
            foreach ($e in $all) {
                try {
                    $n = $e.Current.Name
                    if (-not $n) { continue }
                    if ($n -eq $Name) {
                        if (-not $Type -or $e.Current.ControlType.ProgrammaticName -eq "ControlType.$Type") { $target = $e; break }
                    } elseif ($n -like "*$Name*" -and -not $fallback) {
                        if (-not $Type -or $e.Current.ControlType.ProgrammaticName -eq "ControlType.$Type") { $fallback = $e }
                    }
                } catch { }
            }
        }
        if (-not $target) { $target = $fallback }
        if (-not $target) {
            @{ ok = $false; error = "没找到控件：$Name"; window = $scope.Current.Name } | ConvertTo-Json -Compress
            exit 0
        }
        $r = $target.Current.BoundingRectangle
        $cx = [int]($r.X + $r.Width / 2)
        $cy = [int]($r.Y + $r.Height / 2)
        $how = "mouse"
        try {
            $p = $target.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
            $p.Invoke()
            $how = "invoke"
        } catch {
            [WzMouse]::Click($cx, $cy)
        }
        @{ ok = $true; clicked = $target.Current.Name; type = $target.Current.ControlType.ProgrammaticName;
           x = $cx; y = $cy; how = $how } | ConvertTo-Json -Compress
        exit 0
    }
} catch {
    @{ ok = $false; error = "$($_.Exception.Message)" } | ConvertTo-Json -Compress
    exit 1
}
