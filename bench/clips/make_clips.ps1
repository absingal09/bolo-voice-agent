# Regenerates the test clips with the built-in Windows voice (16 kHz, 16-bit, mono).
Add-Type -AssemblyName System.Speech
$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, 'Sixteen', 'Mono')
$clips = Get-Content (Join-Path $PSScriptRoot 'clips.json') -Raw | ConvertFrom-Json
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
foreach ($clip in $clips.PSObject.Properties) {
    $voice.SetOutputToWaveFile((Join-Path $PSScriptRoot "$($clip.Name).wav"), $format)
    $voice.Speak($clip.Value)
}
$voice.Dispose()
