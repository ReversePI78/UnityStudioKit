#Requires -Version 7.0
<#
.SYNOPSIS
Read-only personal harness checks; no external modules required.
.DESCRIPTION
Checks AGENTS line count, required skill metadata and local Markdown references.
Not a complete YAML/Markdown validator, or a Unity runtime check.
Exit codes: 0 = passed, 1 = validation failed, 2 = could not run/read input.
.PARAMETER ProjectRoot
Unity project root. Defaults to two levels above this script, independent of cwd.
#>
[CmdletBinding()]
param([string]$ProjectRoot = (Join-Path $PSScriptRoot '../..'))

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$issues = [System.Collections.Generic.List[string]]::new()
$documents = [System.Collections.Generic.Dictionary[string, string]]::new()
$skillCount = 0
$referenceCount = 0
$agentLineCount = 0
$utf8 = [System.Text.UTF8Encoding]::new($false, $true)

function Add-Issue([string]$Path, [string]$Reason) {
    $displayPath = [System.IO.Path]::GetRelativePath($root, $Path)
    $issues.Add(('{0}: {1}' -f $displayPath, $Reason))
}

function Read-Document([string]$Path) {
    return [System.IO.File]::ReadAllText($Path, $utf8)
}

function Remove-CodeBlocks([string]$Text) {
    $fence = $null
    $result = [System.Collections.Generic.List[string]]::new()
    foreach ($line in [regex]::Split($Text, '\r?\n')) {
        if ($null -eq $fence) {
            $match = [regex]::Match($line, '^\s{0,3}(?<fence>\x60{3,}|~{3,})')
            if ($match.Success) {
                $fence = $match.Groups['fence'].Value
                $result.Add('')
                continue
            }
        }
        else {
            $closingPattern = '^\s{0,3}' + [regex]::Escape($fence.Substring(0, 1)) + '{' + $fence.Length + ',}\s*$'
            if ($line -match $closingPattern) { $fence = $null }
            $result.Add('')
            continue
        }
        $result.Add($line)
    }
    return $result -join [char]10
}

function Check-Reference([string]$Document, [string]$Target, [string]$BasePath) {
    $targetPath = $Target.Trim().Trim('<', '>')
    if ($targetPath -match '^(#|//)' -or
        ($targetPath -match '^[a-zA-Z][a-zA-Z0-9+.-]*:' -and $targetPath -notmatch '^[a-zA-Z]:[\\/]') -or
        $targetPath -match '[<>]|\$\{|\{\{') { return }
    $targetPath = ($targetPath -split '#', 2)[0]
    if ([string]::IsNullOrWhiteSpace($targetPath)) { return }
    $targetPath = [System.Uri]::UnescapeDataString($targetPath)
    $resolved = if ([System.IO.Path]::IsPathRooted($targetPath)) {
        [System.IO.Path]::GetFullPath($targetPath)
    }
    else {
        [System.IO.Path]::GetFullPath((Join-Path $BasePath $targetPath))
    }
    $script:referenceCount++
    if (-not (Test-Path -LiteralPath $resolved)) {
        Add-Issue $Document "missing local reference: $Target"
    }
}

try {
    $root = (Resolve-Path -LiteralPath $ProjectRoot).ProviderPath
    if (-not (Test-Path -LiteralPath $root -PathType Container)) {
        throw 'ProjectRoot must be a directory.'
    }
    $agentPath = Join-Path $root 'AGENTS.md'
    if (-not (Test-Path -LiteralPath $agentPath -PathType Leaf)) {
        Add-Issue $agentPath 'required AGENTS.md is missing'
    }
    else {
        $agentText = Read-Document $agentPath
        $documents.Add($agentPath, $agentText)
        $agentLineCount = [System.IO.File]::ReadAllLines($agentPath, $utf8).Length
        if ($agentLineCount -gt 250) {
            Add-Issue $agentPath "line count $agentLineCount exceeds 250"
        }
    }

    # Include project hook/agent instructions. Empty placeholders remain intentionally unconfigured; do not parse TOML here.
    foreach ($folder in @('docs/ai', '.agents/skills', '.codex', '.claude')) {
        $folderPath = Join-Path $root $folder
        if (-not (Test-Path -LiteralPath $folderPath -PathType Container)) { continue }
        foreach ($file in Get-ChildItem -LiteralPath $folderPath -Filter '*.md' -File -Recurse -Force) {
            $text = Read-Document $file.FullName
            if (-not [string]::IsNullOrWhiteSpace($text)) {
                $documents.Add($file.FullName, $text)
            }
        }
    }

    # 이 하네스가 배포하는 역할만 검사한다. 사용자가 추가한 역할의 권한은 그대로 둔다.
    $readRoles = @('game_design_lead', 'game_art_lead', 'unity_development_lead', 'unity_explorer', 'unity_docs_researcher', 'unity_reviewer')
    $writeRoles = @('game_design_producer', 'game_art_producer', 'unity_developer', 'unity_validator')
    $roleFolder = Join-Path $root '.codex/agents'
    if (Test-Path -LiteralPath (Join-Path $roleFolder 'STUDIO_WORKFLOW.md')) {
        foreach ($name in ($readRoles + $writeRoles)) {
            $rolePath = Join-Path $roleFolder "$name.toml"
            if (-not (Test-Path -LiteralPath $rolePath -PathType Leaf)) {
                Add-Issue $rolePath '필수 역할이 없습니다.'
                continue
            }
            $source = Read-Document $rolePath
            $mode = if ($name -in $writeRoles) { 'workspace-write' } else { 'read-only' }
            if ($source -cnotmatch ('(?m)^name\s*=\s*"' + $name + '"\s*$') -or
                $source -cnotmatch ('(?m)^sandbox_mode\s*=\s*"' + $mode + '"\s*$') -or
                $source -cnotmatch '(?m)^\[agents\]\s+enabled\s*=\s*false\s*$') {
                Add-Issue $rolePath "역할 이름·권한($mode)·재위임 금지를 확인하세요."
            }
        }
    }

    # Claude 레이어가 있는 프로젝트는 가져오기·역할·훅의 실제 파일도 확인한다.
    $claudePath = Join-Path $root 'CLAUDE.md'
    if ((Test-Path -LiteralPath $claudePath) -or (Test-Path -LiteralPath (Join-Path $root '.claude'))) {
        foreach ($rel in @('CLAUDE.md', '.claude/settings.local.json', '.claude/hooks/run-verification.sh', '.claude/hooks/post-tool-failure.py', '.claude/.sync-claude.json', 'scripts/ai/sync-claude.ps1')) {
            if (-not (Test-Path -LiteralPath (Join-Path $root $rel) -PathType Leaf)) { Add-Issue (Join-Path $root $rel) 'required Claude file is missing' }
        }
        if (Test-Path -LiteralPath $claudePath -PathType Leaf) {
            $claudeText = Read-Document $claudePath
            $documents.Add($claudePath, $claudeText)
            if ($claudeText -notmatch '(?m)^@AGENTS\.md\s*$') { Add-Issue $claudePath 'AGENTS.md import is missing' }
        }
        foreach ($role in Get-ChildItem -LiteralPath (Join-Path $root '.codex/agents') -Filter '*.toml' -File) {
            $generated = Join-Path $root ".claude/agents/$($role.BaseName).md"
            if (-not (Test-Path -LiteralPath $generated -PathType Leaf)) { Add-Issue $generated 'Claude role is missing'; continue }
            $roleText = Read-Document $generated
            if ($role.BaseName -in ($readRoles + $writeRoles)) {
                $tools = [regex]::Match($roleText, '(?m)^disallowedTools:\s*([^\r\n]+)').Groups[1].Value -split '\s*,\s*'
                foreach ($tool in @('Write', 'Edit', 'MultiEdit', 'NotebookEdit')) {
                    if (($tool -in $tools) -ne ($role.BaseName -in $readRoles)) {
                        Add-Issue $generated "원본과 Claude의 $tool 제한이 일치하지 않습니다."
                    }
                }
            }
            $patterns = @(
                ('(?m)^name:\s*' + [regex]::Escape($role.BaseName) + '\s*$'),
                '(?m)^description:\s*\S', '(?m)^model:\s*inherit\s*$', '(?m)^disallowedTools:.*\bAgent\b'
            )
            foreach ($pattern in $patterns) {
                if ($roleText -notmatch $pattern) { Add-Issue $generated 'role metadata or delegation restriction is missing' }
            }
        }
        $settingsPath = Join-Path $root '.claude/settings.local.json'
        if (Test-Path -LiteralPath $settingsPath -PathType Leaf) {
            try {
                $settings = Read-Document $settingsPath | ConvertFrom-Json -AsHashtable
                foreach ($event in @('PreToolUse', 'PostToolUse', 'PostToolUseFailure', 'Stop')) {
                    $handlers = @($settings.hooks[$event] | ForEach-Object { $_.hooks } | Where-Object { $_.command -like '*run-verification.sh*' })
                    if ($handlers.Count -ne 1) { Add-Issue $settingsPath "$event must register the common Claude hook exactly once" }
                    elseif ($event -eq 'PostToolUseFailure' -and $handlers[0].command -notmatch '--failure\s*$') { Add-Issue $settingsPath 'failure adapter is not connected' }
                }
            }
            catch { Add-Issue $settingsPath "invalid Claude hook settings: $($_.Exception.Message)" }
        }
    }

    foreach ($skillRootRelative in @('.agents/skills', '.claude/skills')) {
    $skillsRoot = Join-Path $root $skillRootRelative
    if (Test-Path -LiteralPath $skillsRoot -PathType Container) {
        foreach ($folder in Get-ChildItem -LiteralPath $skillsRoot -Directory -Force) {
            $skillPath = Join-Path $folder.FullName 'SKILL.md'
            if (-not (Test-Path -LiteralPath $skillPath -PathType Leaf)) { continue }
            if (-not $documents.ContainsKey($skillPath)) { continue }
            $text = $documents[$skillPath]
            if ($skillRootRelative -eq '.agents/skills') { $skillCount++ }
            $header = [regex]::Match($text, '\A---\r?\n(?<body>.*?)\r?\n---(?:\r?\n|\z)', 'Singleline')
            if (-not $header.Success) {
                Add-Issue $skillPath 'missing frontmatter delimiters'
                continue
            }
            $body = $header.Groups['body'].Value
            foreach ($field in @('name', 'description')) {
                $fieldPattern = '(?m)^' + $field + ':[ \t]*(?<value>[^\r\n]*)'
                $values = [regex]::Matches($body, $fieldPattern)
                if ($values.Count -ne 1) {
                    Add-Issue $skillPath "required field '$field' must appear exactly once"
                    continue
                }
                $value = $values[0].Groups['value'].Value.Trim()
                $quotedValue = $false
                if ($value.Length -ge 2 -and
                    (($value.StartsWith('"') -and $value.EndsWith('"')) -or
                     ($value.StartsWith("'") -and $value.EndsWith("'")))) {
                    $quotedValue = $true
                    $value = $value.Substring(1, $value.Length - 2).Trim()
                }
                if ($field -eq 'description' -and $value -match '^[|>][+-]?$') {
                    $remaining = $body.Substring($values[0].Index + $values[0].Length)
                    $value = [regex]::Match($remaining, '\A\r?\n(?<lines>(?:[ \t]+[^\r\n]*(?:\r?\n|\z))+)').Groups['lines'].Value.Trim()
                }
                if ([string]::IsNullOrWhiteSpace($value) -or (-not $quotedValue -and $value -match '^(null|~)$|^#')) {
                    Add-Issue $skillPath "required field '$field' is empty"
                }
                elseif ($field -eq 'name' -and
                    ($value -cne $folder.Name -or $value -notmatch '^[a-z0-9]+(?:-[a-z0-9]+)*$' -or $value.Length -ge 64)) {
                    Add-Issue $skillPath "name must match folder '$($folder.Name)' and use fewer than 64 lowercase letters, digits or hyphens"
                }
            }
        }
    }

    }
    $inlineCodePattern = [string][char]96 + '[^' + [char]96 + '\r\n]*' + [char]96
    # Literal inline/image links and reference destinations; fenced examples excluded.
    $linkPattern = '\[[^\]\r\n]*\]\(\s*(?<target><[^>\r\n]+>|(?:\\.|[^\s()])+(?:\((?:\\.|[^()])*\)(?:\\.|[^\s()])*)*)'
    $referencePattern = '(?m)^\s{0,3}\[[^\]\r\n]+\]:\s*(?<target><[^>\r\n]+>|\S+)'
    foreach ($entry in $documents.GetEnumerator() | Sort-Object Key) {
        $prose = Remove-CodeBlocks $entry.Value
        $prose = [regex]::Replace($prose, $inlineCodePattern, '')
        foreach ($pattern in @($linkPattern, $referencePattern)) {
            foreach ($match in [regex]::Matches($prose, $pattern)) {
                Check-Reference $entry.Key $match.Groups['target'].Value (Split-Path $entry.Key -Parent)
            }
        }
    }

    # Backtick paths in AGENTS tables are rooted at the Unity project.
    if ($documents.ContainsKey($agentPath)) {
        $codePathPattern = [string][char]96 + '(?<target>[^' + [char]96 + ']+)' + [char]96
        foreach ($line in [regex]::Split((Remove-CodeBlocks $documents[$agentPath]), '\r?\n')) {
            if ($line -notmatch '^\s*\|') { continue }
            foreach ($match in [regex]::Matches($line, $codePathPattern)) {
                Check-Reference $agentPath $match.Groups['target'].Value $root
            }
        }
    }

    if ($issues.Count -gt 0) {
        foreach ($issue in $issues) { Write-Output "FAIL $issue" }
        Write-Output "FAIL harness: $($issues.Count) issue(s)"
        exit 1
    }
    Write-Output "PASS harness: AGENTS $agentLineCount/250 lines; $skillCount skills; $referenceCount local references"
    Write-Output 'Checked metadata, role restrictions and file existence; not full syntax or runtime behavior.'
    exit 0
}
catch {
    Write-Output "ERROR harness: $($_.Exception.Message)"
    exit 2
}
