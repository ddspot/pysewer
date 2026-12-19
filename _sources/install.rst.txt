.. SPDX-FileCopyrightText: 2023 Helmholtz Centre for Environmental Research (UFZ)
.. SPDX-License-Identifier: GPL-3.0-only

============
Installation
============

pysewer needs Python 3.10 or newer (see `Python versions`_). You can
install it in three ways:

- **With pip**, from PyPI. This is the fastest way to use pysewer.
- **With conda and uv**, from the repository. Use it to develop pysewer, or
  when you need a reproducible environment.
- **On an HPC system**, in a job script (see `On an HPC system`_).

Choose a flavour
----------------

The core package designs networks and writes the bundle and the HTML report.
The *extras* add optional features. Install only what you need.

.. list-table::
   :header-rows: 1
   :widths: 22 30 48

   * - Flavour
     - Command
     - What you get
   * - **Core** (light)
     - ``pip install pysewer``
     - Preprocessing, routing, design, population estimate (``none``,
       ``floor_area``, ``ghsl``), export, the ``pysewer`` command and the
       interactive HTML report. No matplotlib.
   * - **Plot**
     - ``pip install "pysewer[plot]"``
     - Core, plus static figures with matplotlib: :mod:`pysewer.plotting`,
       ``pysewer.viz.mpl`` and ``pysewer profile --png``.
   * - **Fetch**
     - ``pip install "pysewer[fetch]"``
     - Core, plus the download of roads and buildings from OpenStreetMap
       (osmnx) or Overture Maps (overturemaps): ``pysewer fetch`` and
       ``pysewer run --bbox``.
   * - **All**
     - ``pip install "pysewer[all]"``
     - Core, plot and fetch.
   * - **Dev**
     - ``uv pip install -e ".[dev]"``
     - Tools to develop pysewer: pytest, ruff, JupyterLab.
   * - **Docs**
     - ``uv pip install -e ".[docs]"``
     - Sphinx and the theme, to build this documentation.

You can combine extras, for example ``pip install "pysewer[plot,fetch]"``.

Which flavour do I need?

- You embed pysewer in another tool (for example the
  `Elan <https://elan-gis.org>`_ QGIS plugin) and give it your own files:
  **core**.
- You give pysewer your own DEM, roads and buildings, and you look at the
  results in the HTML report: **core**.
- You want pysewer to download the roads and buildings for a bounding box:
  **fetch**.
- You make figures in a notebook or a script: **plot**.
- You are not sure: **all**.

.. note::

   The HTML report needs no extra. It is one HTML file. The browser loads
   the map and plot libraries from a CDN when you open it, so it needs an
   internet connection to show the map.

   If you call a plotting function without matplotlib, pysewer raises an
   ``ImportError`` that names the ``plot`` extra. The fetch functions do
   the same for the ``fetch`` extra.

Python versions
---------------

Some dependencies do not yet support every Python version. Use this table
to choose the version and the way to install.

.. list-table::
   :header-rows: 1
   :widths: 12 22 22 44

   * - Python
     - pip
     - conda and uv
     - Notes
   * - 3.10
     - core and plot only
     - core and plot only
     - The ``fetch`` extra does not install: overturemaps 2 needs Python
       3.11 or newer. Tested by hand, not in CI.
   * - 3.11
     - yes
     - yes
     - The version of ``environment.yml``. Tested in CI.
   * - 3.12
     - yes
     - yes
     - Tested in CI (PyPI wheels only).
   * - 3.13
     - yes
     - yes
     - Tested by hand (PyPI wheels only).
   * - 3.14
     - **no**
     - yes
     - pip fails: fiona has no wheels for 3.14 yet. With conda, the
       environment solves; not tested.
   * - 3.15
     - **no**
     - yes
     - pip fails: fiona has no wheels for 3.15 yet. Tested by hand with
       conda.

For Python 3.14 or 3.15, create the conda environment with the newer
Python, then install pysewer with uv:

.. code-block:: bash

    sed 's/python=3.11/python=3.15/' environment.yml > environment-py315.yml
    mamba env create -f environment-py315.yml -n pysewer315
    mamba activate pysewer315
    uv pip install -e .

pysewer will replace fiona with pyogrio, so that pip works on all
versions (`issue 5 <https://codebase.helmholtz.cloud/wasp/pysewer/-/work_items/5>`_).

Install with pip
----------------

.. code-block:: bash

    python -m venv .venv
    source .venv/bin/activate          # Windows: .venv\Scripts\activate
    pip install "pysewer[all]"
    pysewer --version

The geospatial libraries (GDAL through rasterio, fiona and pyogrio; GEOS
through shapely; PROJ through pyproj) come as binary wheels. If no wheels
exist for your platform, or if pip fails to build one of them, use the conda
and uv installation below.

Install with conda and uv
-------------------------

This is the installation for development. It uses two layers:

1. **Native layer (conda or mamba).** The geospatial C libraries (GDAL,
   PROJ, GEOS, rasterio, fiona, geopandas, shapely, …) come from
   ``environment.yml``. Do not install these with pip.
2. **PyPI layer (uv).** The pure-Python dependencies and the editable
   install of pysewer come from ``pyproject.toml``.

We recommend `Miniforge <https://github.com/conda-forge/miniforge>`_ (it
contains mamba) and `uv <https://docs.astral.sh/uv/>`_.

**Step 1. Clone the repository.**

.. code-block:: bash

    git clone https://codebase.helmholtz.cloud/wasp/pysewer.git
    cd pysewer

**Step 2. Create the conda environment (native layer).**

.. code-block:: bash

    mamba env create -f environment.yml    # creates the "pysewer" environment

The environment already contains matplotlib, osmnx and overturemaps, so the
``plot`` and ``fetch`` features work without more steps. For a fully
reproducible environment, create it from the lock file instead:
``conda-lock install -n pysewer conda-lock.yml``.

**Step 3. Install pysewer with uv (PyPI layer).**

.. code-block:: bash

    mamba activate pysewer
    uv pip install -e ".[dev]"

``uv pip install`` installs into the active environment. ``make env-local``
does steps 2 and 3 together.

**Step 4. Check the installation.**

.. code-block:: bash

    make doctor                       # checks the two layers and the imports
    python -m pytest tests/ -q        # runs the test suite

On an HPC system
----------------

pysewer runs on one CPU core and needs no GPU. An HPC system is useful when
you design many networks, for example many areas or a sweep of settings.
Each design is a separate job, or a separate task of a job array.

The commands below are an example for a system with
`Slurm <https://slurm.schedmd.com>`_ and environment modules. The names of
the modules, partitions and folders are different on each system. Ask your
HPC support or read the documentation of your system.

**1. Make the environment once, on a login node.**

Put the environment on a file system with enough space (often called
"work", "project" or "scratch"), not in your home folder.

.. code-block:: bash

    module load miniforge3             # the name differs on each system
    mamba env create -f environment.yml -p /path/to/envs/pysewer
    mamba activate /path/to/envs/pysewer
    uv pip install -e .                # or: pip install "pysewer[all]"

If your system has no conda module, use a Python module and a virtual
environment with ``pip install "pysewer[all]"`` instead.

**2. Get the input data before the job starts.**

Compute nodes often have no internet access. If you use ``--bbox``, fetch
the data on the login node into a shared cache. Then run the job with
``--offline``, which reads only the cache:

.. code-block:: bash

    pysewer fetch --bbox 12.30,51.31,12.31,51.315 --cache-dir /path/to/cache

If you give your own DEM, roads and buildings, copy them to the shared file
system. Then the job needs no internet.

**3. Write a job script.** This script designs one network for each line of
``areas.txt``. Each line holds a name and a bounding box, for example
``leipzig 12.30,51.31,12.31,51.315``.

.. code-block:: bash

    #!/bin/bash
    #SBATCH --job-name=pysewer
    #SBATCH --array=1-20               # one task for each line of areas.txt
    #SBATCH --cpus-per-task=1
    #SBATCH --mem=8G                   # increase it for large areas
    #SBATCH --time=02:00:00
    #SBATCH --output=logs/%x_%A_%a.out

    set -euo pipefail
    module load miniforge3
    source "$(conda info --base)/etc/profile.d/conda.sh"
    conda activate /path/to/envs/pysewer

    # Some numerical libraries start one thread for each core of the node.
    export OMP_NUM_THREADS=1

    read -r name bbox < <(sed -n "${SLURM_ARRAY_TASK_ID}p" areas.txt)

    pysewer run --bbox "$bbox" --offline --cache-dir /path/to/cache \
        --out "results/${name}.gpkg" --report "results/${name}.html" \
        --progress jsonl

Submit it with:

.. code-block:: bash

    mkdir -p logs results
    sbatch run_pysewer.sh

Notes:

- The memory depends on the number of buildings and on the DEM size. Run
  one area first, read the peak memory with ``sacct -j <jobid>
  --format=MaxRSS``, and set ``--mem`` with a margin.
- ``--progress jsonl`` writes one JSON line for each step to the log, which
  is easy to read with a script.
- To sweep a setting, use ``--set`` in the job script, for example
  ``--set optimization.tmax=4``. See :doc:`user_guide/cli`.
- On a system with PBS, LSF or another scheduler, the steps are the same.
  Only the ``#SBATCH`` lines and the name of the task index change.
