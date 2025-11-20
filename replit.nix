{ pkgs }: {
  deps = [
    pkgs.python311
    pkgs.playwright-driver
    pkgs.chromium
    pkgs.glib
    pkgs.gtk3
    pkgs.libxkbcommon
    pkgs.xorg.libX11
    pkgs.xorg.libXcomposite
    pkgs.xorg.libXdamage
    pkgs.xorg.libXrandr
    pkgs.xorg.libXcursor
    pkgs.xorg.libXi
    pkgs.xorg.libXtst
    pkgs.freetype
    pkgs.fontconfig
  ];
}
