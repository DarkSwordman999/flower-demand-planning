"""Optional side-by-side integration; run with installed main backend and local ML tree."""
from .serve import app as research_app
from .serving_common import mount_research

def app():
    from floraplan.main import create_app
    base=create_app()
    research=research_app()
    mount_research(base,research,path="/api/ml")
    return mount_research(base,research,path="/ml")
