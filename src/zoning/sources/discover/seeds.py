from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class JurisdictionSeed:
    name: str
    slug: str
    type: str
    county_name: str
    official_website_url: str
    planning_url: Optional[str] = None
    code_url: Optional[str] = None
    gis_url: Optional[str] = None
    zoning_map_url: Optional[str] = None
    future_land_use_url: Optional[str] = None


PRIORITY_UTAH_JURISDICTIONS = [
    JurisdictionSeed("Salt Lake City", "salt-lake-city", "city", "Salt Lake", "https://www.slc.gov/", "https://www.slc.gov/planning/", "https://codelibrary.amlegal.com/codes/saltlakecityut/latest/overview", "https://www.slc.gov/maps/", None, None),
    JurisdictionSeed("Lehi", "lehi", "city", "Utah", "https://www.lehi-ut.gov/", "https://www.lehi-ut.gov/community-development/", "https://codelibrary.amlegal.com/codes/lehiut/latest/overview", "https://lehi.maps.arcgis.com/", None, None),
    JurisdictionSeed("Draper", "draper", "city", "Salt Lake", "https://www.draperutah.gov/", "https://www.draperutah.gov/department/community-development/", "https://codelibrary.amlegal.com/codes/draperut/latest/overview", "https://www.draperutah.gov/maps/", None, None),
    JurisdictionSeed("Herriman", "herriman", "city", "Salt Lake", "https://www.herriman.gov/", "https://www.herriman.gov/community-development", "https://codelibrary.amlegal.com/codes/herrimanut/latest/overview", "https://www.herriman.gov/gis", None, None),
    JurisdictionSeed("Saratoga Springs", "saratoga-springs", "city", "Utah", "https://www.saratogaspringsutah.gov/", "https://www.saratogaspringsutah.gov/230/Community-Development", "https://codelibrary.amlegal.com/codes/saratogaspringsut/latest/overview", "https://www.saratogaspringsutah.gov/266/Maps", None, None),
    JurisdictionSeed("Eagle Mountain", "eagle-mountain", "city", "Utah", "https://eaglemountain.gov/", "https://eaglemountain.gov/departments/planning/", "https://codelibrary.amlegal.com/codes/eaglemtnut/latest/overview", "https://eaglemountain.maps.arcgis.com/", None, None),
    JurisdictionSeed("South Jordan", "south-jordan", "city", "Salt Lake", "https://www.sjc.utah.gov/", "https://www.sjc.utah.gov/142/Planning-Zoning", "https://codelibrary.amlegal.com/codes/southjordanut/latest/overview", "https://sjc.maps.arcgis.com/", None, None),
    JurisdictionSeed("Riverton", "riverton", "city", "Salt Lake", "https://www.rivertonutah.gov/", "https://www.rivertonutah.gov/departments/community_development/index.php", "https://codelibrary.amlegal.com/codes/rivertonut/latest/overview", "https://www.rivertonutah.gov/maps/", None, None),
    JurisdictionSeed("Heber City", "heber-city", "city", "Wasatch", "https://www.heberut.gov/", "https://www.heberut.gov/149/Planning", "https://codelibrary.amlegal.com/codes/hebercityut/latest/overview", "https://www.heberut.gov/200/GIS", None, None),
    JurisdictionSeed("St. George", "st-george", "city", "Washington", "https://www.sgcity.org/", "https://www.sgcity.org/planning/", "https://library.municode.com/ut/st._george/codes/code_of_ordinances", "https://www.sgcity.org/maps/", None, None),
    JurisdictionSeed("Utah County", "utah-county", "county", "Utah", "https://www.utahcounty.gov/", "https://www.utahcounty.gov/LU/", None, "https://gis.utahcounty.gov/", None, None),
    JurisdictionSeed("Salt Lake County", "salt-lake-county", "county", "Salt Lake", "https://www.saltlakecounty.gov/", "https://www.saltlakecounty.gov/planning/", None, "https://slco.maps.arcgis.com/", None, None),
    JurisdictionSeed("Washington County", "washington-county", "county", "Washington", "https://www.washco.utah.gov/", "https://www.washco.utah.gov/departments/community-development/", None, "https://gis.washco.utah.gov/", None, None),
]
