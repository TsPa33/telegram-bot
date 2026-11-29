"""Windows smoke test for the workflow at the smallest supported window size."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from unittest import TestCase, skipUnless
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader


@skipUnless(os.name == 'nt', 'GUI geometry acceptance on native Windows runner')
class GUIWorkflowTest(TestCase):
    def test_actions_are_visible_without_scrolling(self):
        from unittest.mock import patch
        source = Path(__file__).with_name('carpot_local_aleto.pyw')
        loader = SourceFileLoader('local_aleto_gui_test', str(source))
        app = module_from_spec(spec_from_loader(loader.name, loader))
        loader.exec_module(app)
        with TemporaryDirectory() as temporary:
            with patch.object(app, 'DATA_DIR', Path(temporary)), patch.object(
                    app, 'DB_PATH', Path(temporary) / 'local_aleto.sqlite3'):
                root = tk.Tk()
                try:
                    root.geometry('980x660+0+0')
                    gui = app.MainWindow(root)
                    gui.studio.show("workflow")
                    root.update()
                    self.assertFalse(gui.candidate_panel.winfo_ismapped())
                    for widget in (gui.start_btn, gui.export_btn, gui.upload_btn,
                                   gui.discover_btn, gui.vehicle_box):
                        self.assertTrue(widget.winfo_ismapped(), repr(widget))
                        self.assertGreater(widget.winfo_height(), 15)
                        self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(),
                                             root.winfo_rooty() + root.winfo_height())
                    gui.events.put(('candidates',
                                    ['https://aleto.ua/car/polestar-2-2021-/']))
                    gui._poll()
                    root.update()
                    self.assertTrue(gui.candidate_panel.winfo_ismapped())
                    self.assertEqual(gui.catalogue.get(), 'https://aleto.ua/car/polestar-2-2021-/')
                    gui.query.set('підшипник')
                    gui._reset_filters()
                    self.assertEqual(gui.query.get(), '')
                    from contextlib import closing
                    from batch_store import replace_directory
                    with closing(app.connect_db()) as db:
                        replace_directory(db,[
                            {'url':'https://aleto.ua/car/bmw-x5-g05-2019-2023/',
                             'manufacturer':'BMW','model':'X5','generation':'G05','first_year':2019,'last_year':2023},
                            {'url':'https://aleto.ua/car/audi-a4-b9-2016-2020/',
                             'manufacturer':'Audi','model':'A4','generation':'B9','first_year':2016,'last_year':2020},
                        ])
                    gui.brand.set('BMW')
                    gui._cascade()
                    self.assertEqual(tuple(gui.cascade_boxes['model'][0]['values']), ('X5',))
                    gui.model.set('X5')
                    gui._cascade_options(selected='model')
                    self.assertEqual(tuple(gui.cascade_boxes['generation'][0]['values']), ('G05',))
                    gui.studio.show('batch')
                    gui.studio.batch_panel.mode.set('Декілька виробників')
                    gui.studio.batch_panel.select_all()
                    gui.studio.batch_panel.add()
                    gui.studio.batch_panel.poll()
                    root.update()
                    self.assertTrue(gui.studio.batch_panel.table.winfo_ismapped())
                    self.assertEqual(len(gui.studio.batch_panel.table.get_children()), 2)
                finally:
                    root.destroy()
