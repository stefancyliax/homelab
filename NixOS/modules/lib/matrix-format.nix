{ pkgs }:

pkgs.python3Packages.toPythonModule (
  pkgs.runCommand "agy-matrix-format"
    {
      propagatedBuildInputs = [
        pkgs.python3Packages.markdown-it-py
        pkgs.python3Packages.nh3
      ];
    }
    ''
      install -Dm644 ${./matrix_format.py} "$out/${pkgs.python3.sitePackages}/matrix_format.py"
    ''
)
