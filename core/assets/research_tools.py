"""科研工具与数据目录。条目标识来自 ClawsGO 1.1.5 安装包。"""
from __future__ import annotations

from importlib import metadata
import re
from shutil import which
import sys

_SOFTWARE = """
abinit accelerate admiral aeon aer aerosandbox afni agda airgr akshare alt-ergo ambertools amuse
ants apollo aqp arc arm-none-eabi-gcc artemis ase astrometry astropy auto-07p autogluon avogadro
ax-platform bakta bambi bart bedtools bertini bertopic bilby bioc-annotation biogeme biomod2
biopython bismark blast bnlearn bowtie2 brms busco bwa cado-nfs cadquery calculix capytaine
carta casatools category-encoders causal-learn causalimpact causalml cdo cdsapi cellpose
cellprofiler cfgrib checkm2 chromadb chrome chronos-forecasting ciao cjoint clawpack cloudy
clusterprofiler cmdstan cnmaps cntext cobaya cocoa5 cocotb collatex comparegroups complexheatmap
control cp2k crispresso2 cvxpy cytoscape dada2 dalextra darts dcm2niix dear deeptools deepxde
delphes demography deseq2 dftb dharma diffusers dowhy ds9 dssat duckdb dwsim eddypro edfbrowser
edger eeglab efatools einsteinpy einsteintoolkit energyplus epir epoch extremes ezdxf fairlearn
faster-whisper fastp fastsurfer featurecounts fenicsx fermi ffmpeg fgsea fhir-resources fiji
firedrake fixest flaml flexpart flexsurv flux foldseek form freecad frf2 fsl galpy gamlss
gammapy gatk gdal gdsfactory geant4 geemap gempy genomicranges gensim geoda geogebra geopandas
georinex gephi ggpubr ggtree gimp girth glum gmatconsole gmsh gmt gmtsar gnuradio gpytorch
graph-tool grass gretl gromacs gsas2 gsdesign gseapy gstat gsw gtsummary gudhi gymnasium h2o
hanlp heasoft heemod highdicom hmmer hxmt ibis-framework idaes ifcopenshell igv imodels implicit
inla invest iqtree isabelle isis isochrones isoplotr itensors itk iverilog jalview java jiebar
julia julia-dyn julia-korg julia-oscar julia-stats jupyterlab keras kicad kissat kknn kraken2
kwant ladybug lammps landscapemetrics lavaan lean learnr lhapdf librecad libredwg libreoffice
lifelines lightkurve lime litellm llama-cpp-python lme4 lmfit macs3 mafft mantid mapie matchit
mathics3 matplotlib maxima mdanalysis medaka medsam2 medspacy mesa mesa-star meta metafor meteva
metpy metview mg5_amc micromamba mindquantum minimap2 mirt missranger mixedmodels mlflow mlxtend
mne mne-bids modelsummary modeltime modflow monai monocle3 mricrogl msolve mujoco multiqc
multiwfn musescore music21 ncl netket netlogo networkx neuralforecast neurokit2 neuron nextflow
ngspice nibabel nimare nimble njoy nlmixr2 nltk node nonlinloc ns3 numpy nwchem obspy oce octave
oggm ompython oneapi onnx oommf opacus openai openair openbabel openebgm openfast openfermion
openfoam opengate openmc openmdao openml openmodelica openquake openscad openseespy openslide
opentsne openturns openvsp orange-canvas orthanc ortools otb otree ovito pandapower pandas
pandoc papaja paraview parselmouth pastas pcse pdal pennylane perplex petitradtrans pharmpy
phonopy picard pint plantri plasmapy plastimatch plink2 plotly plumed pmdarima pomegranate poppy
praat pride prokka prsice pspp psychonetrics pvlib pwt10 pybamm pydicom pyextremes pyfixest
pygam pygimli pygmt pygplates pykeen pykrige pymc pymc-extras pymedphys pymol pymoo pymupdf pyod
pyomo pypeit pyqpanda3 pyradiomics pyscf pysheds pyspark pyspedas pystac-client pythia8 python
python-flint python-sat pytmd pyvisa pyvista pywavelets qca qe qgis qiime2 qiskit qualcoder
quanteda quantmod quarto qupath qutip r r-torch rcmdr rdkit rdrobust recommenderlab refund
regenie riskfolio-lib riskregression river rivet rmgarch roboticstoolbox rocq root ros2 rstanarm
sagemath salmon samtools sasview satpy sb3-contrib sbi scanpy scikit-fda scikit-fem scikit-learn
scikit-rf scikit-survival scilab scipp scran scvi-tools sdv sectionproperties segyio
seismic-unix seminr semopy sensemakr seqkit seurat sextractor sf shapeit5 shenfun simpeg simpy
sits skyfield smac smr snakemake snap snappy snippy snpeff spades spm sra-toolkit stacks star
statnet statsmodels stellarium stim streamlit stylo su2 sumo sunpy survey survminer swatplus
symbolics sympy synth synthea synthpop tabpfn targets tenpy tensorflow tespy tesseract texlive
texmacs tiatoolbox tidyverse tlaplus topcat torch torchgeo torchxrayvision totalsegmentator
trafilatura transformers triqs tsfresh twosamplemr tximport typst ultralytics uproot vampire
vampire-serial vep vina vosviewer wanniertools wbgapi wdi weasis wgcna whitebox wntr wradlib wrf
xarray xclim xesmf xfoil xgboost xsuite xtb xwrf yambo ydata-profiling yellowbrick
""".split()

_DATASETS = """
airfoils aizynth astrometry bakta barrolee bearing blast busco caldb casa cbdb celltypist
checkm2 chgis chianti chroma clcd clinvar cobaya cremona cru dftb diamond dustmaps ephemeris
etopo forcefields geant4 gebco go gpaw-setups gwosc hanlp hf hg38 hxmt-caldb icd isisdata
isochrones kraken2 lexicon lhapdf medmnist mesh metamath mfa mimic-code mlip mm10 mr msd
mujoco_menagerie naif nltk ontology openmc orekit-data pfam pgx phm physionet pisa prt pseudo
psl pyspectral qiime2 qog scispacy seaborn-data sklearn sncosmo stanza tabpfn taxonomy tcm
templateflow textmodels tides torchgeo torchvision totalsegmentator trds udpipe uniprot weather
whisper woa23 wpp wps_geog yolo
""".split()

_CLI = {
    'bedtools': 'bedtools', 'ffmpeg': 'ffmpeg', 'git': 'git', 'graphviz': 'dot',
    'imagemagick': 'magick', 'inkscape': 'inkscape', 'julia': 'julia', 'pandoc': 'pandoc',
    'quarto': 'quarto', 'r': 'Rscript', 'ripgrep': 'rg', 'samtools': 'samtools',
    'sqlite': 'sqlite3', 'typst': 'typst',
}
_ENTRY = {'python': 'code', 'matplotlib': 'figure'}


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def list_research_tools() -> list[dict]:
    installed = set()
    for distribution in metadata.distributions():
        name = distribution.metadata.get('Name')
        if name:
            installed.add(_normalized(name))
    commands = {name for name, binary in _CLI.items() if which(binary)}
    if sys.executable:
        commands.add('python')
    software = [
        {
            'id': name, 'kind': 'software',
            'detected': name in commands or _normalized(name) in installed,
            'entry': _ENTRY.get(name, ''),
        }
        for name in _SOFTWARE
    ]
    return software + [
        {'id': name, 'kind': 'data', 'detected': False, 'entry': ''} for name in _DATASETS
    ]
