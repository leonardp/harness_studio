{
  description = "Declarative Harness Engineering Studio (NiceGUI + SQLite)";

  inputs = {
    nixpkgs.url = "github:nixos/nixpkgs/nixos-unstable";

    pyproject-nix = {
      url = "github:pyproject-nix/pyproject.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    uv2nix = {
      url = "github:pyproject-nix/uv2nix";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    pyproject-build-systems = {
      url = "github:pyproject-nix/build-system-pkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.uv2nix.follows = "uv2nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      nixpkgs,
      pyproject-nix,
      uv2nix,
      pyproject-build-systems,
      ...
    }:
    let
      inherit (nixpkgs) lib;
      forAllSystems = lib.genAttrs [ "x86_64-linux" "aarch64-linux" ];

      # Lazily evaluated only for `packages` and `apps` (`nix build` / `nix run`)
      workspace = uv2nix.lib.workspace.loadWorkspace { workspaceRoot = ./.; };

      overlay = workspace.mkPyprojectOverlay {
        sourcePreference = "wheel";
      };

      pythonSets = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          python = pkgs.python3;
        in
        (pkgs.callPackage pyproject-nix.build.packages {
          inherit python;
        }).overrideScope
          (
            lib.composeManyExtensions [
              pyproject-build-systems.overlays.wheel
              overlay
            ]
          )
      );

      venvs = forAllSystems (
        system:
        pythonSets.${system}.mkVirtualEnv "harness-studio-env" workspace.deps.default
      );
    in
    {
      # Lightweight dev shell: avoids uv2nix editable build overhead; run with `uv run ...`
      devShells = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          default = pkgs.mkShell {
            packages = [
              pkgs.python3
              pkgs.uv
            ];

            env = {
              UV_PYTHON = "${pkgs.python3}/bin/python3";
              UV_PYTHON_DOWNLOADS = "never";
              LD_LIBRARY_PATH = lib.makeLibraryPath [ pkgs.stdenv.cc.cc.lib ];
            };
          };
        }
      );

      packages = forAllSystems (system: {
        default = venvs.${system};
      });

      apps = forAllSystems (
        system:
        let
          venv = venvs.${system};
          mkApp = binName: {
            type = "app";
            program = "${venv}/bin/${binName}";
          };
        in
        {
          default = mkApp "harness-studio";
          viewer = mkApp "harness-studio-viewer";
          editor = mkApp "harness-studio-editor";
          admin = mkApp "harness-studio-admin";
          bootstrap = mkApp "harness-studio-bootstrap";
          search = mkApp "harness-studio-search";
        }
      );
    };
}
