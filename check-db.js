import db from './src/config/db.js';

async function checkSchema() {
  try {
    const tables = ['users', 'projects', 'api_keys','announcements','analytics_events'];
    for (const table of tables) {
      const hasTable = await db.schema.hasTable(table);
      if (!hasTable) {
          console.log(`Table ${table} does not exist`);
          continue;
      }
      
      const info = await db(table).columnInfo();
      console.log(`\n--- Column Info for ${table} ---`);
      console.log(JSON.stringify(info, null, 2));
    }
    
    await db.destroy();
    process.exit(0);
  } catch (err) {
    if (db && db.destroy) await db.destroy();
    console.error(err);
    process.exit(1);
  }
}

checkSchema();
