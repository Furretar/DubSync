# nix-shell environment for DubSync (host or VM): ./run.sh uses it automatically.
{ pkgs ? import <nixpkgs> { } }:
pkgs.mkShell {
  packages = [
    (pkgs.python3.withPackages (p: with p; [ numpy scipy pyside6 soxr faster-whisper opencc ]))
    pkgs.ffmpeg
    pkgs.mkvtoolnix-cli
  ];
  shellHook = ''export HF_HUB_DISABLE_TELEMETRY=1'';
}
