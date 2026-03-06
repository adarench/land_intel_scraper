from zoning.db.init_db import create_all
from zoning.db.session import get_session
from zoning.services import discover_jurisdictions


def main():
    create_all()
    with get_session() as session:
        print(discover_jurisdictions(session))


if __name__ == "__main__":
    main()
