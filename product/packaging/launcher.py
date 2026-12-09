"""配布版の起動口。"""
import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from rrs.app import main
    main()
